"""Shared managed-child credential handshake; does not authorize CodexRunner."""
import sys

from managed_launch_credential import verify_and_consume_credential


def verify_initial_child(root, project, launch_id, run_id, max_rounds, stream=None):
    """Read the short-lived secret from stdin and consume its bound credential."""
    stream = sys.stdin if stream is None else stream
    secret = stream.readline(258)
    if not secret.endswith("\n") or len(secret) > 257:
        raise RuntimeError("Missing or malformed managed launch secret")
    return verify_and_consume_credential(root, project, launch_id, run_id,
                                         secret.rstrip("\r\n"), purpose="initial",
                                         max_rounds=max_rounds)


def verify_resume_child(root, project, launch_id, run_id, max_rounds, stream=None):
    """Resume uses a separate purpose-bound grant and credential."""
    stream = sys.stdin if stream is None else stream
    secret = stream.readline(258)
    if not secret.endswith("\n") or len(secret) > 257:
        raise RuntimeError("Missing or malformed managed resume secret")
    return verify_and_consume_credential(root, project, launch_id, run_id,
                                         secret.rstrip("\r\n"), purpose="resume",
                                         max_rounds=max_rounds)
