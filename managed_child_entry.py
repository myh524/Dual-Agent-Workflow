"""Shared managed-child credential handshake and process-local runner permit."""
import sys

from managed_launch_credential import verify_and_consume_credential


_PERMIT_SEAL = object()


class _RunnerPermit:
    def __init__(self, seal):
        if seal is not _PERMIT_SEAL:
            raise RuntimeError("Invalid runner permit")
        self._seal = seal


def valid_runner_permit(permit):
    return isinstance(permit, _RunnerPermit) and permit._seal is _PERMIT_SEAL


def verify_initial_child(root, project, launch_id, run_id, max_rounds, stream=None):
    """Read the short-lived secret from stdin and consume its bound credential."""
    stream = sys.stdin if stream is None else stream
    secret = stream.readline(258)
    if not secret.endswith("\n") or len(secret) > 257:
        raise RuntimeError("Missing or malformed managed launch secret")
    verify_and_consume_credential(root, project, launch_id, run_id,
                                  secret.rstrip("\r\n"), purpose="initial",
                                  max_rounds=max_rounds)
    return _RunnerPermit(_PERMIT_SEAL)


def verify_resume_child(root, project, launch_id, run_id, max_rounds, stream=None):
    """Resume uses a separate purpose-bound grant and credential."""
    stream = sys.stdin if stream is None else stream
    secret = stream.readline(258)
    if not secret.endswith("\n") or len(secret) > 257:
        raise RuntimeError("Missing or malformed managed resume secret")
    verify_and_consume_credential(root, project, launch_id, run_id,
                                  secret.rstrip("\r\n"), purpose="resume",
                                  max_rounds=max_rounds)
    return _RunnerPermit(_PERMIT_SEAL)
