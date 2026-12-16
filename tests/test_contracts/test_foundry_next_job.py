"""The job marked for a Foundry printer must agree with the actual automatic sender."""
from datetime import datetime

import pytest
from sqlalchemy import event, text

from core.attended_hours import DAYS, set_attended_hours
from core.farm_time import set_farm_timezone
from modules.jobs import not_before
from modules.jobs.completion_summary import next_suggestion
from modules.jobs.scheduler_job_order import set_job_order
from modules.printers import dispatch
from modules.printers.dispatch_loading import preview_jobs
from modules.printers.models import Printer
from modules.printers.plate_clear import select_plate_clear
from tests.test_contracts.test_missing_print_file import MESSAGE, dispatch_case, queue, review_db, window


def floor(client, query=''):
    response = client.get('/api/jobs?include_next=true' + query)
    assert response.status_code == 200
    return [job for job in response.json() if job.get('next_on_printer')]


@pytest.fixture
def pair(queue):
    engine, client, path, sent = queue
    path.write_bytes(b'G90\n')
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET item_name='Lid',queue_position=1 WHERE id=53"))
        conn.execute(text("UPDATE jobs SET item_name='Box',queue_position=2,priority=3 WHERE id=54"))
    return queue


@pytest.mark.parametrize('case', ['held', 'future', 'priority', 'education', 'missing', 'shortest'])
def test_card_and_dispatch_agree(pair, case):
    engine, client, path, sent = pair
    with engine.begin() as conn:
        if case == 'held':
            conn.execute(text("UPDATE jobs SET hold=TRUE WHERE id=53"))
        elif case == 'future':
            conn.execute(text("UPDATE jobs SET not_before='2099-01-01' WHERE id=53"))
        elif case == 'priority':
            conn.execute(text("UPDATE jobs SET queue_position=9 WHERE id=53"))
        elif case == 'missing':
            path.unlink()
        elif case == 'shortest':
            conn.execute(text("UPDATE jobs SET priority=3,quantity=1,duration_hours=CASE id WHEN 53 THEN 4 ELSE 1 END,"
                              "created_at=CURRENT_TIMESTAMP WHERE printer_id=59"))
            conn.execute(text("INSERT INTO system_config(key,value) VALUES('scheduler_job_order',:mode)"),
                         {'mode': '"shortest_first"'})
        else:
            # The second Education job has a better priority but cannot pass its held head.
            conn.execute(text("UPDATE jobs SET status='scheduled',printer_id=59,hold=TRUE,queue_position=0 WHERE id=13"))
            conn.execute(text("UPDATE education_submissions SET status='scheduled',approved_printer_id=59 WHERE job_id=13"))
            conn.execute(text("INSERT INTO models(id,name,org_id) VALUES(56,'Student part',1)"))
            conn.execute(text("UPDATE print_files SET model_id=56 WHERE id=55"))
            conn.execute(text("UPDATE jobs SET model_id=56 WHERE id=53"))
            conn.execute(text("INSERT INTO education_upload_operations(operation_id,org_id,user_id,state,reserved_bytes,"
                              "accounted_bytes) VALUES('second',1,1,'committed',0,0)"))
            conn.execute(text("INSERT INTO education_submissions(org_id,operation_id,job_id,print_file_id,model_id,"
                              "cost_center_id,submitted_by,status,lifecycle_revision,approved_printer_id) "
                              "VALUES(1,'second',53,55,56,7,1,'scheduled',1,59)"))
    job, = floor(client)
    assert job['display_name'] == ('Lid' if case == 'priority' else 'Box')
    assert job['next_on_printer'] == 'next'
    dispatch.attempt_dispatch(59)
    assert sent == [job['id']]


@pytest.mark.parametrize('case,reason', [('held', 'on_hold'), ('future', 'scheduled_later'),
                                        ('approval', 'awaiting_approval'), ('missing', 'dispatch_refused')])
def test_waiting_fallback_names_the_job_and_reason(pair, case, reason):
    engine, client, path, _ = pair
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='cancelled' WHERE id=54"))
        if case == 'held':
            conn.execute(text("UPDATE jobs SET hold=TRUE WHERE id=53"))
        elif case == 'future':
            conn.execute(text("UPDATE jobs SET not_before='2099-01-01' WHERE id=53"))
        elif case == 'approval':
            conn.execute(text("UPDATE jobs SET status='submitted',printer_id=NULL,target_type='specific',"
                              "target_filter='59' WHERE id=53"))
        else:
            path.unlink()
    job, = floor(client)
    assert job['display_name'] == 'Lid' and job['next_on_printer'] == 'waiting'
    assert job['waiting_reason']['code'] == reason
    if case == 'missing':
        assert job['waiting_reason']['detail'] == MESSAGE


@pytest.mark.parametrize('kind', ['specific', '', None])
def test_pin_and_refresh_and_page_boundaries(pair, kind):
    engine, client, _, _ = pair
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='pending',printer_id=NULL,target_type=:kind,target_filter='59' WHERE id=53"),
                     {'kind': kind})
    assert not floor(client, '&limit=1')
    assert [job['id'] for job in floor(client)] == [54]
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='cancelled' WHERE id=54"))
    job, = floor(client)
    assert job['id'] == 53 and job['next_on_printer'] == 'waiting'


def test_hidden_first_job_does_not_promote_a_visible_job(pair):
    engine, client, _, _ = pair
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET id=984312,charged_to_org_id=2,item_name='Other organization' WHERE id=53"))
    response = client.get('/api/jobs?printer_id=59&include_next=true')
    assert response.status_code == 200 and response.headers['X-Total-Count'] == '1'
    assert 'Other organization' not in response.text and '984312' not in response.text
    visible, = response.json()
    assert visible['id'] == 54 and 'next_on_printer' not in visible


def test_reservation_changes_the_send_but_not_the_card(pair, tier_license):
    tier_license('enterprise')
    engine, client, _, _ = pair
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET charged_to_user_id=1 WHERE id=54"))
        conn.execute(text("INSERT INTO printer_reservations(printer_id,reserved_for_user_id,starts_at,ends_at,note,created_at) "
                          "VALUES(59,1,datetime('now','-1 hour'),datetime('now','+1 hour'),'',CURRENT_TIMESTAMP)"))
    assert [job['id'] for job in floor(client)] == [53]
    assert [job['id'] for job in dispatch._scheduled_candidates(59)] == [54]


@pytest.mark.parametrize('mark', ['job', 'file'])
def test_controlled_order_and_visibility_are_separate(pair, tier_license, mark):
    tier_license('enterprise')
    engine, client, _, _ = pair
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(88,'Restricted')"))
        if mark == 'file':
            conn.execute(text("INSERT INTO controlled_files(file_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                              "VALUES(55,'CUI',88,'Secure',7,'test',CURRENT_TIMESTAMP)"))
        else:
            conn.execute(text("INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                              "VALUES(53,'CUI',88,'Secure',7,'test',CURRENT_TIMESTAMP)"))
    assert [job['id'] for job in floor(client)] == [54]
    assert [job['id'] for job in dispatch._scheduled_candidates(59)] == [54]
    with engine.begin() as conn:
        conn.execute(text("UPDATE printers SET tags=:tags WHERE id=59"), {'tags': '["Secure"]'})
    assert dispatch._scheduled_candidates(59)[0]['id'] == 53
    assert not floor(client)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(88,3)"))
    assert [job['id'] for job in floor(client)] == [53]


def enable_finish(db, tier_license):
    tier_license("pro")
    set_job_order(db, "attended_finish")
    set_farm_timezone(db, "UTC")
    set_attended_hours(db, {"enabled": True, "weekly": {day: [["05:00", "22:00"]] for day in DAYS}})
    db.commit()


def test_attended_finish_all_selectors(pair, review_db, tier_license, monkeypatch):
    _, client, _, sent = pair
    db = review_db
    now = datetime(2026, 12, 5, 21)
    monkeypatch.setattr(not_before, "now_utc", lambda: now)
    enable_finish(db, tier_license)
    db.execute(text("UPDATE jobs SET status='pending',priority=3,quantity=1,created_at=:now,"
                    "duration_hours=CASE id WHEN 53 THEN 2 ELSE 9 END WHERE printer_id=59"), {"now": now})
    assert next_suggestion(db, db.get(Printer, 59), at=now)["job_id"] == 54
    db.execute(text("UPDATE jobs SET status='waiting_plate_clear' WHERE printer_id=59"))
    assert select_plate_clear(db, [59])[0] == {59: 54}
    db.execute(text("UPDATE jobs SET status='scheduled' WHERE printer_id=59"))
    db.commit()
    assert [job["id"] for job in floor(client)] == [54]
    assert preview_jobs(db.connection(), {59}) == {59: 54}
    db.rollback()
    dispatch.attempt_dispatch(59)
    assert sent == [54]


@pytest.mark.parametrize('plate', [False, True])
@pytest.mark.parametrize('attended', [False, True])
def test_whole_floor_read_count_is_constant(pair, plate, attended, review_db, tier_license):
    if attended:
        enable_finish(review_db, tier_license)
    engine, client, _, _ = pair
    def count(start, stop):
        with engine.begin() as conn:
            for pid in range(start, stop):
                conn.execute(text("INSERT INTO printers(id,name,is_active,api_type,org_id,gcode_state) "
                                  "VALUES(:id,:name,TRUE,'moonraker',1,'IDLE')"), {'id': pid, 'name': str(pid)})
                conn.execute(text("INSERT INTO models(id,name,org_id) VALUES(:id,'Part',1)"), {'id': pid})
                conn.execute(text("INSERT INTO print_files(id,model_id,filename,stored_path,org_id) "
                                  "SELECT :id,:id,:name,stored_path,1 FROM print_files WHERE id=52"),
                             {'id': pid, 'name': str(pid)})
                conn.execute(text("INSERT INTO jobs(model_id,item_name,status,printer_id,charged_to_org_id) "
                                  "VALUES(:id,'Part','scheduled',:id,1)"), {'id': pid})
                if attended:
                    conn.execute(text("INSERT INTO jobs(model_id,item_name,status,printer_id,charged_to_org_id,quantity,duration_hours) "
                                      "VALUES(:id,'Other','scheduled',:id,1,1,9)"), {'id': pid})
            if plate:
                conn.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id>=59"))
                conn.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                                  "SELECT id,'Done','completed','2026-01-01','2026-01-02' FROM printers "
                                  "WHERE id>=:start AND id<:stop"), {'start': start, 'stop': stop})
        reads = []
        def record(conn, cursor, statement, *args):
            reads.append(statement)
        event.listen(engine, 'before_cursor_execute', record)
        try:
            assert len(floor(client)) == stop - 100 + 1
        finally:
            event.remove(engine, 'before_cursor_execute', record)
        return len(reads)
    floor(client)  # Let the license and app initialize before measuring the two refreshes.
    assert count(100, 101) == count(101, 139)
