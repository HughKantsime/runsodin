from importlib import import_module

import pytest
from sqlalchemy.exc import IntegrityError

from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_archive_original_upgrade(native_engine):
    old = import_module('core.schema.migrations.099_timelapse_archive')
    new = import_module('core.schema.migrations.102_timelapse_original')
    with native_engine.begin() as db:
        old.apply(db)
        db.execute(old.copies.insert().values(nonce='a', timelapse_id=1, digest='a'*64, byte_count=3,
                                              relative_name='name', phase='verified'))
        new.apply(db)
        new.apply(db)
        assert db.execute(new.copies.select()).one().original == 'present'
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(new.copies.update().values(original='missing'))
        db.execute(new.copies.update().values(original='removed'))
        new.after_restore(db)
        row = db.execute(new.copies.select()).one()
        assert row.original == 'removed' and row.phase == 'claimed'
