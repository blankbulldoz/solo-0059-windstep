from .cleaning import clean
from .devices import bump_revision, get_device, provision
from .errors import Rejected
from .handover import conditional_release, issue_credential
from .journal import record
from .logical_io import append, trim
from .maintenance import close_zone, finish_zone, reset_zone


COMMANDS = {'append': append, 'trim': trim, 'close': close_zone, 'finish': finish_zone,
            'reset': reset_zone, 'clean': clean,
            'read-credential': issue_credential,
            'read-lease': issue_credential,
            'conditional-release': conditional_release,
            'conditional-trim': conditional_release,
            'guarded-trim': conditional_release}


def create(db, raw):
    with db.session(True) as conn:
        device = provision(conn, raw)
        record(conn, device, 0, 'provision', 'accepted', device.geometry.describe())
        return device.describe()


def apply(db, device_id, command, raw):
    action = COMMANDS.get(command)
    if action is None:
        raise Rejected('route', '操作入口不存在', 404)
    with db.session(True) as conn:
        device = get_device(conn, device_id)
        conn.execute('SAVEPOINT media_command')
        try:
            result, changed = action(conn, device, raw)
        except Rejected as failure:
            conn.execute('ROLLBACK TO media_command')
            details = failure.describe()
            seq = record(conn, device, device.revision, command, 'refused', details)
            outcome = (failure.status, {**details, 'revision': device.revision, 'seq': seq})
        else:
            revision = bump_revision(conn, device) if changed else device.revision
            seq = record(conn, device, revision, command, 'accepted', result)
            outcome = (200, {**result, 'revision': revision, 'seq': seq})
        conn.execute('RELEASE media_command')
        return outcome
