"""Select publication proof from original persisted job scope, never current env."""
from contract_transition_readback import TRANSACTION, validate_identity
from publication_link import _job, read_eager_publication_link
from publication_link_deferred import read_deferred_publication_link

MODE_SQL="""select request_scope from public.business_compute_jobs
where job_id=%s and job_type='recalculate_project_rollups'"""


def read_publication_link(connection, identity, expected_receipt):
    validate_identity(identity)
    if connection.execute(TRANSACTION).fetchall()!=[{'readonly':'on','isolation':'repeatable read'}]:
        raise ValueError('Publication mode requires original RO/RR transaction')
    rows=connection.execute(MODE_SQL,(_job(expected_receipt),)).fetchall()
    if len(rows)!=1 or type(rows[0].get('request_scope')) is not dict:
        raise ValueError('Original publication mode missing')
    scope=rows[0]['request_scope']
    if 'publication_mode' not in scope:
        return read_eager_publication_link(connection,identity,expected_receipt)
    if scope['publication_mode']=='deferred_v1':
        return read_deferred_publication_link(connection,identity,expected_receipt)
    # The frozen admission function removes explicit eager spelling; do not
    # guess semantics for a malformed/unrecognized historical job scope.
    raise ValueError('Unrecognized persisted publication mode')
