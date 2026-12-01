"""Shelf-stock seals shared by spool moves and the filament ledger."""


def seal_key(spool_id):
    return f'inventory.sealed.{spool_id}'


def break_spool_seal(run, spool_id):
    run('DELETE FROM system_config WHERE key=:key', {'key': seal_key(spool_id)})
