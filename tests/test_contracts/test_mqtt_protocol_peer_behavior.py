"""Actual Paho MQTT 3.1.1 exchange with an owned loopback protocol peer."""
import json
import socket
import socketserver
import threading
import time
import pytest

# Exercises Pro/Enterprise-gated routes (cert-fix-G tier gates): run under a real signed license.
pytestmark = pytest.mark.usefixtures("enterprise_license")

@pytest.fixture
def mqtt_peer(request,tmp_path,monkeypatch):
    request.node.peer_connections = []
    packets=[]
    disconnected=threading.Event()
    published=threading.Event()
    connected=threading.Event()
    released=threading.Event()
    request.node.peer_events=(connected,released)
    config=getattr(request,'param',{})
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(15 if config in ("paired", "energy") else 5)
            def read_exact(size):
                data=b''
                while len(data)<size:
                    chunk=self.request.recv(size-len(data))
                    if not chunk:raise EOFError
                    data+=chunk
                return data
            try:
                while True:
                    header=read_exact(1)[0];length=0;multiplier=1
                    while True:
                        digit=read_exact(1)[0];length+=(digit&127)*multiplier
                        if not digit&128:break
                        multiplier*=128
                    body=read_exact(length);packets.append((header,body))
                    if header>>4==1:
                        request.node.peer_connections.append(self.request)
                        connected.set()
                        if config=='mute':continue
                        if config=='accept_on_release':
                            if not released.wait(timeout=10):return
                        if config=='refuse_on_release':
                            released.wait(timeout=30);self.request.sendall(b'\x20\x02\x00\x05');continue
                        self.request.sendall(b'\x20\x02\x00\x05' if config is True else b'\x20\x02\x00\x00')
                    elif header>>4==3:published.set()
                    elif header>>4==8:
                        self.request.sendall(b'\x90\x03' + body[:2] + b'\x00')
                    elif header>>4==10:
                        self.request.sendall(b'\xb0\x02' + body[:2])
                    elif header>>4==12:self.request.sendall(b'\xd0\x00')
                    elif header>>4==14:
                        disconnected.set();break
            except (EOFError,TimeoutError,ConnectionError):pass
    if config == "paired":
        # Exercise the same wire exchange without needing a TCP listening port.
        workers = []

        def connect(address, **kwargs):
            assert address == ("127.0.0.1", 1883)
            client, peer = socket.socketpair()

            def serve():
                with peer:
                    Handler(peer, address, None)
            worker = threading.Thread(target=serve, daemon=True)
            workers.append(worker)
            worker.start()
            return client

        def wakeup_pair():
            pair = socket.socketpair()
            for end in pair:
                end.setblocking(False)
            return pair

        monkeypatch.setattr("paho.mqtt.client._socketpair_compat", wakeup_pair)
        monkeypatch.setattr(socket, "create_connection", connect)
        try:
            yield 1883, packets, disconnected, published, None
        finally:
            for worker in workers:
                worker.join(timeout=5)
        return
    cert_path=None
    server_class=socketserver.ThreadingTCPServer
    if isinstance(config,dict) and config.get('tls'):
        import ssl,ipaddress
        from datetime import datetime,timedelta,timezone
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'Synthetic MQTT peer')])
        san=x509.SubjectAlternativeName([x509.DNSName('mismatch.invalid')] if config.get('wrong_host') else [x509.IPAddress(ipaddress.ip_address('127.0.0.1'))])
        now=datetime.now(timezone.utc)
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1)).add_extension(san,critical=False).sign(key,hashes.SHA256()))
        cert_path=tmp_path/'synthetic-peer.pem';cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path=tmp_path/'synthetic-peer-key.pem';key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()));key_path.chmod(0o600)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(str(cert_path),str(key_path))
        class TLSServer(socketserver.ThreadingTCPServer):
            def get_request(self):
                socket,address=super().get_request();socket.settimeout(3)
                try:return context.wrap_socket(socket,server_side=True),address
                except Exception:socket.close();raise
        server_class=TLSServer
    server=server_class(('127.0.0.1',0),Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    try:yield server.server_address[1],packets,disconnected,published,cert_path
    finally:released.set();server.shutdown();server.server_close();worker.join(timeout=2)


def test_diagnostic_real_connect_publish_disconnect_and_wire_payload(mqtt_peer,monkeypatch):
    from modules.notifications import mqtt_republish
    port,packets,disconnected,_,_=mqtt_peer
    monkeypatch.delenv('ODIN_ITAR_MODE',raising=False)
    result=mqtt_republish.test_connection('127.0.0.1',port,topic_prefix='synthetic/local/')
    assert result['success'] is True
    # The call returns once its bytes are handed to the socket; the peer's reader thread can still
    # be behind. DISCONNECT is the last packet, so wait for it before reading what the peer saw.
    # Seen once in 120 runs under load on 2026-12-23: PUBLISH not yet in the list (register B261).
    assert disconnected.wait(timeout=5)
    connects=[body for header,body in packets if header>>4==1]
    assert len(connects)==1 and connects[0][:7]==b'\x00\x04MQTT\x04'
    publications=[(header,body) for header,body in packets if header>>4==3]
    assert len(publications)==1
    header,body=publications[0];size=int.from_bytes(body[:2],'big')
    assert body[2:2+size]==b'synthetic/local/test'
    assert header&7==0
    payload=json.loads(body[2+size:]);assert payload['source']=='odin'
    assert payload['message']=='Connection test successful'
    assert any(header>>4==14 for header,body in packets)

def _publish_packets(packets):
    return [body for header,body in packets if header>>4==3]

@pytest.mark.parametrize('mqtt_peer',['refuse_on_release'],indirect=True)
def test_real_broker_refusal_cannot_be_reported_as_success(mqtt_peer,monkeypatch,request):
    """The peer holds its refusal until the test releases it, so a diagnostic that doesn't wait
    for CONNACK would publish and report success every time, not only when timing allows."""
    from modules.notifications import mqtt_republish
    port,packets,disconnected,_,_=mqtt_peer
    connected,released=request.node.peer_events
    monkeypatch.delenv('ODIN_ITAR_MODE',raising=False)
    monkeypatch.setattr(mqtt_republish,'_CONNACK_WAIT_SECONDS',60)
    results=[]
    worker=threading.Thread(target=lambda:results.append(mqtt_republish.test_connection('127.0.0.1',port)),daemon=True)
    worker.start()
    try:
        assert connected.wait(timeout=10)
        worker.join(timeout=2)
        assert worker.is_alive() and results==[]  # still waiting for the broker's answer
        assert _publish_packets(packets)==[]
    finally:
        released.set()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert results==[{'success':False,'message':'MQTT broker refused the connection'}]
    assert _publish_packets(packets)==[]
    assert any(header>>4==1 for header,body in packets)

@pytest.mark.parametrize('mqtt_peer',['mute'],indirect=True)
def test_mute_broker_is_reported_as_no_answer_not_as_a_refusal(mqtt_peer,monkeypatch):
    from modules.notifications import mqtt_republish
    port,packets,disconnected,_,_=mqtt_peer
    monkeypatch.delenv('ODIN_ITAR_MODE',raising=False)
    monkeypatch.setattr(mqtt_republish,'_CONNACK_WAIT_SECONDS',0.2)
    result=mqtt_republish.test_connection('127.0.0.1',port)
    assert result=={'success':False,'message':'MQTT broker did not answer'}
    assert any(header>>4==1 for header,body in packets)
    assert _publish_packets(packets)==[]

from tests.test_contracts.test_education_review_workflow import review_db

@pytest.mark.parametrize('mqtt_peer',[{}, {'tls':True}],indirect=True)
@pytest.mark.parametrize('authenticated',[False,True])
def test_configured_publisher_real_wire_and_synthetic_auth_fields(mqtt_peer,review_db,monkeypatch,authenticated):
    from sqlalchemy import text
    from modules.notifications import mqtt_republish
    port,packets,disconnected,published,certificate=mqtt_peer
    if certificate:monkeypatch.setenv('SSL_CERT_FILE',str(certificate))
    monkeypatch.delenv('ODIN_ITAR_MODE',raising=False)
    monkeypatch.setattr(mqtt_republish,'engine',review_db.get_bind())
    monkeypatch.setattr(mqtt_republish,'_client',None)
    monkeypatch.setattr(mqtt_republish,'_config_cache',None)
    monkeypatch.setattr(mqtt_republish,'_config_ts',0)
    # The stop below waits for CONNACK; give a loaded machine more than the product's one second.
    monkeypatch.setattr(mqtt_republish,'_STOP_CONNACK_WAIT_SECONDS',10)
    values={'mqtt_republish_use_tls':'true' if certificate else 'false','mqtt_republish_enabled':'true','mqtt_republish_host':'127.0.0.1','mqtt_republish_port':str(port),'mqtt_republish_topic_prefix':'synthetic/publisher','mqtt_republish_username':'synthetic-user' if authenticated else '','mqtt_republish_password':'synthetic-noncredential' if authenticated else ''}
    for key,value in values.items():review_db.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value)'),{'key':key,'value':value})
    review_db.commit()
    try:
        mqtt_republish.republish_telemetry(9,'Synthetic Printer',{'progress':0,'temperature':21})
        assert published.wait(timeout=3)
        connect=next(body for header,body in packets if header>>4==1)
        assert bool(connect[7]&128) is authenticated
        assert bool(connect[7]&64) is authenticated
        fields=[];offset=10
        while offset<len(connect):
            size=int.from_bytes(connect[offset:offset+2],'big');offset+=2
            fields.append(connect[offset:offset+size].decode());offset+=size
        if authenticated:assert fields[1:]==['synthetic-user','synthetic-noncredential']
        else:assert len(fields)==1
        header,body=next((header,body) for header,body in packets if header>>4==3)
        size=int.from_bytes(body[:2],'big')
        assert body[2:2+size]==b'synthetic/publisher/synthetic_printer/status'
        payload=json.loads(body[2+size:]);assert payload['progress']==0 and payload['temperature']==21 and payload['printer_id']==9
        assert header&7==0
    finally:mqtt_republish.disconnect()
    assert disconnected.wait(timeout=2)
    assert mqtt_republish._client is None


@pytest.fixture
def publisher(review_db, monkeypatch):
    from modules.notifications import mqtt_republish
    monkeypatch.delenv('ODIN_ITAR_MODE', raising=False)
    monkeypatch.setattr(mqtt_republish, 'engine', review_db.get_bind())
    monkeypatch.setattr(mqtt_republish, '_client', None)
    monkeypatch.setattr(mqtt_republish, '_client_started', 0.0)
    config = dict(host='127.0.0.1', port=1883, username='', password='', topic_prefix='test', use_tls=False)
    monkeypatch.setattr(mqtt_republish, '_get_config', lambda: config)
    yield mqtt_republish
    mqtt_republish.disconnect()


@pytest.mark.parametrize('mqtt_peer', ['accept_on_release'], indirect=True)
def test_stop_after_first_publish_reads_connack_before_disconnect(mqtt_peer, publisher, monkeypatch, request):
    port, packets, disconnected, published, _ = mqtt_peer
    connected, released = request.node.peer_events
    publisher._get_config()['port'] = port
    publisher.republish_fleet(1, 1, 0, 1)
    assert connected.wait(5)
    client = publisher._client
    is_connected = client.is_connected
    checks = []

    def check_connection():
        checks.append(is_connected())
        released.set()  # Only answer CONNECT once retirement has begun.
        return checks[-1]

    monkeypatch.setattr(client, 'is_connected', check_connection)
    # A loaded machine can leave the peer or the client thread unscheduled for over a second.
    monkeypatch.setattr(publisher, '_STOP_CONNACK_WAIT_SECONDS', 10)
    publisher.invalidate_cache()
    assert checks[0] is False and checks[-1] is True
    assert disconnected.wait(5) and published.is_set()
    assert [header >> 4 for header, _ in packets] == [1, 3, 14]


@pytest.mark.parametrize('mqtt_peer', ['mute'], indirect=True)
def test_stop_is_bounded_when_broker_never_answers(mqtt_peer, publisher, request):
    publisher._get_config()['port'] = mqtt_peer[0]
    publisher.republish_fleet(1, 1, 0, 1)
    assert request.node.peer_events[0].wait(5)
    start = time.monotonic()
    publisher.disconnect()
    # The wait itself is one second; the rest is room for a loaded machine.
    assert time.monotonic() - start < 5
    assert publisher._client is None


@pytest.mark.parametrize('retire', ['disconnect', 'invalidate_cache'])
def test_other_thread_can_publish_while_retirement_waits(publisher, monkeypatch, retire):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from core import itar_connect

    waiting, release, published = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def check_connection():
        waiting.set()
        return release.is_set()

    old = SimpleNamespace(is_connected=check_connection, disconnect=lambda: calls.append('disconnect'),
                          loop_stop=lambda: calls.append('loop_stop'))
    new = SimpleNamespace(connect=lambda *a, **k: 0, loop_start=lambda: 0, is_connected=lambda: True,
                          publish=lambda *a, **k: published.set(), disconnect=lambda: None, loop_stop=lambda: None)
    monkeypatch.setattr(itar_connect, 'mqtt_client', lambda *a, **k: new)
    monkeypatch.setattr(publisher, '_client', old)
    monkeypatch.setattr(publisher, '_STOP_CONNACK_WAIT_SECONDS', 10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stopping = pool.submit(getattr(publisher, retire))
        try:
            assert waiting.wait(5)
            pool.submit(publisher.republish_fleet, 1, 1, 0, 1).result(timeout=5)
            assert published.is_set() and not stopping.done()
        finally:
            release.set()
        stopping.result(timeout=5)
    assert calls == ['disconnect', 'loop_stop']


def test_publisher_waiting_on_a_settings_save_uses_the_saved_broker(publisher, monkeypatch):
    """A publish that meets a settings save must not cache a client for the broker just replaced."""
    from types import SimpleNamespace
    from core import itar_connect

    settings = {'now': dict(publisher._get_config(), host='old.invalid')}
    dialled = []

    def client_for(host, *a, **k):
        dialled.append(host)
        return SimpleNamespace(connect=lambda *a, **k: 0, loop_start=lambda: 0, is_connected=lambda: True,
                               disconnect=lambda: None, loop_stop=lambda: None)

    monkeypatch.setattr(publisher, '_get_config', lambda: settings['now'])
    monkeypatch.setattr(itar_connect, 'mqtt_client', client_for)
    results = []
    with publisher._client_lock:  # the save holds the lock while it detaches the old client
        worker = threading.Thread(target=lambda: results.append(publisher._get_client()), daemon=True)
        worker.start()
        time.sleep(0.3)  # let the publisher reach the lock; reading the settings before it is the fault
        settings['now'] = dict(settings['now'], host='new.invalid')
    worker.join(timeout=5)
    assert results and results[0] is publisher._client
    assert dialled == ['new.invalid']


def test_replacing_a_stale_client_does_not_wait_for_its_connack(publisher, monkeypatch):
    from types import SimpleNamespace
    from core import itar_connect

    calls = []

    def check_connection():
        calls.append('check')
        return False

    old = SimpleNamespace(is_connected=check_connection, disconnect=lambda: calls.append('disconnect'),
                          loop_stop=lambda: calls.append('loop_stop'))
    new = SimpleNamespace(connect=lambda *a, **k: 0, loop_start=lambda: 0, is_connected=lambda: True,
                          disconnect=lambda: None, loop_stop=lambda: None)
    monkeypatch.setattr(itar_connect, 'mqtt_client', lambda *a, **k: new)
    monkeypatch.setattr(publisher, '_client', old)
    monkeypatch.setattr(publisher, '_STOP_CONNACK_WAIT_SECONDS', 10)
    start = time.monotonic()
    assert publisher._get_client() is new
    # One check decides the client is stale; its connect grace is over, so retirement asks no more.
    assert calls == ['check', 'disconnect', 'loop_stop'] and time.monotonic() - start < 2


def test_cleanup_attempts_both_steps_when_connection_check_and_disconnect_fail(publisher):
    calls = []

    class Client:
        def is_connected(self):
            raise RuntimeError

        def disconnect(self):
            calls.append('disconnect')
            raise RuntimeError

        def loop_stop(self):
            calls.append('loop_stop')
            raise RuntimeError

    publisher._stop_client(Client())
    assert calls == ['disconnect', 'loop_stop']


@pytest.mark.parametrize('mqtt_peer,trusted,expected',[
    ({'tls':True},True,True),({'tls':True},False,False),
    ({'tls':True,'wrong_host':True},True,False),
],indirect=['mqtt_peer'])
def test_real_tls_trust_and_hostname_validation(mqtt_peer,monkeypatch,trusted,expected):
    from modules.notifications import mqtt_republish
    port,packets,disconnected,published,certificate=mqtt_peer
    monkeypatch.delenv('ODIN_ITAR_MODE',raising=False)
    if trusted:monkeypatch.setenv('SSL_CERT_FILE',str(certificate))
    else:monkeypatch.delenv('SSL_CERT_FILE',raising=False)
    response=mqtt_republish.test_connection('127.0.0.1',port,use_tls=True)
    assert response['success'] is expected
    if expected:
        assert published.wait(timeout=2) and disconnected.wait(timeout=2)
    else:assert packets==[]


def _eventually(condition):
    deadline = time.monotonic() + 8
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.02)


def _report(peer, topic, payload):
    body = len(topic).to_bytes(2, "big") + topic + payload
    assert len(body) < 128
    peer.sendall(bytes([0x30, len(body)]) + body)


@pytest.mark.parametrize("mqtt_peer", ["paired", "energy"], indirect=True)
def test_passive_energy_subscriptions(mqtt_peer, request, review_db, monkeypatch):
    from sqlalchemy import text
    from modules.printers.mqtt_energy import EnergyListener
    from tests.test_contracts.test_energy_tariff import setting

    port, packets, disconnected, _, _ = mqtt_peer
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    peers = request.node.peer_connections
    engine = review_db.get_bind()
    listener = EnergyListener(engine)

    def sources(kind):
        result = []
        for header, body in packets:
            if header >> 4 == kind:
                size = int.from_bytes(body[2:4], "big")
                assert body[4+size:] == (b"\x00" if kind == 8 else b"")
                result.append(body[4:4+size])
        return result

    def totals():
        with engine.connect() as db:
            return dict(db.execute(text("SELECT printer_id,total_kwh FROM plug_energy_reading")).all())

    def configure(sql):
        with engine.begin() as db:
            db.execute(text(sql))
        listener.changed.set()

    setting(review_db, "mqtt_republish_enabled", "true")
    setting(review_db, "mqtt_republish_port", str(port))
    listener.refresh()
    assert listener.client is None
    configure("""INSERT INTO printers(id,name,plug_type,plug_energy_source) VALUES
                 (401,'One','mqtt','a'), (402,'Two','mqtt','a'), (403,'Other','tasmota','ignore'),
                 (404,'No meter','mqtt',NULL)""")
    listener.refresh()
    assert listener.client is None
    setting(review_db, "mqtt_republish_host", "127.0.0.1")
    setting(review_db, "mqtt_republish_enabled", "false")
    listener.refresh()
    assert listener.client is None and not peers
    setting(review_db, "mqtt_republish_enabled", "true")
    listener.start()
    try:
        _eventually(lambda: sources(8) == [b"a"])
        _report(peers[0], b"a", b'{"energy":1,"power":40}')
        _eventually(lambda: totals() == {401: 1, 402: 1})
        configure("UPDATE printers SET plug_energy_source='b' WHERE id=404")
        _eventually(lambda: sources(8) == [b"a", b"b"])
        assert len(peers) == 1
        _report(peers[0], b"a", b"99")
        _report(peers[0], b"b", b'{"aenergy":{"total":3000}}')
        _eventually(lambda: totals() == {401: 1, 402: 1, 404: 3})
        configure("DELETE FROM printers WHERE id IN (401,402)")
        _eventually(lambda: sources(10) == [b"a"])
        assert len(peers) == 1
        peers[0].shutdown(socket.SHUT_RDWR)
        _eventually(lambda: sources(8) == [b"a", b"b", b"b"])
        assert len(peers) == 2
        setting(review_db, "mqtt_republish_username", "reader")
        listener.changed.set()
        _eventually(lambda: len(peers) == 3 and len(sources(8)) == 4)
        setting(review_db, "mqtt_republish_enabled", "false")
        listener.changed.set()
        _eventually(lambda: listener.client is None and sum(h >> 4 == 14 for h, _ in packets) == 2)
        setting(review_db, "mqtt_republish_enabled", "true")
        listener.changed.set()
        _eventually(lambda: len(sources(8)) == 5)
        configure("UPDATE printers SET plug_energy_source=NULL WHERE id=404")
        _eventually(lambda: listener.client is None and sum(h >> 4 == 14 for h, _ in packets) == 3)
        configure("UPDATE printers SET plug_energy_source='b' WHERE id=404")
        _eventually(lambda: len(sources(8)) == 6)
        disconnected.clear()
    finally:
        listener.stop()
    assert disconnected.wait(5)
    assert not _publish_packets(packets)
