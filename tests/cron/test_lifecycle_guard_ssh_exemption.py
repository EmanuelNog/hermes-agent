"""A peer host's gateway may be cycled over ssh; the local gateway may not.

The lifecycle guard scans command text, so `ssh pc2 'systemctl restart hermes-gateway'`
used to match the local-unit rule and be refused even though ssh runs it on another
host.  The action inside an ssh/remote-exec invocation is distinct from a local
lifecycle command; the local shapes must keep being refused.
"""

from __future__ import annotations

import os
import socket

import pytest

from cron.lifecycle_guard import scan_gateway_lifecycle


@pytest.mark.parametrize(
    "command",
    [
        "ssh nogg@pc2 'hermes gateway restart'",
        'ssh pc2 "systemctl restart hermes-gateway"',
        "ssh pc2 'systemctl kill -s TERM hermes-gateway'",
        "ssh pc2 'systemctl stop hermes-gateway'",
        "ssh -o BatchMode=yes pc2 'systemctl restart hermes-gateway'",
        "ssh -p 2222 -l nogg pc2 systemctl restart hermes-gateway",
        "ssh -tt pc2 'systemctl stop hermes-gateway'",
        "ssh pc2 -tt 'systemctl restart hermes-gateway'",
        "ssh pc2 -- 'hermes gateway stop'",
        "ssh pc2 'sudo systemctl restart hermes-gateway'",
        "sudo ssh pc2 'systemctl restart hermes-gateway'",
        'bash -c "ssh pc2 \'systemctl restart hermes-gateway\'"',
        "ssh pc2 'systemctl restart hermes-gateway' && echo done",
        "ssh pc2 'echo ok'; echo ok",
    ],
)
def test_peer_host_lifecycle_over_ssh_is_allowed(command):
    assert scan_gateway_lifecycle(command) == (False, None)


def test_peer_host_remote_pid_kill_is_not_compared_to_local_gateway():
    pid = os.getpid()
    assert scan_gateway_lifecycle(f"ssh pc2 'kill -9 {pid}'", gateway_pid=pid) == (False, None)


@pytest.mark.parametrize(
    "command",
    [
        "systemctl restart hermes-gateway",
        "systemctl stop hermes-gateway",
        "hermes gateway restart",
        "hermes gateway stop",
        "hermes gateway uninstall",
    ],
)
def test_local_lifecycle_shapes_stay_refused(command):
    unsafe, refusal = scan_gateway_lifecycle(command)
    assert unsafe is True
    assert refusal is None


def test_local_gateway_pid_kill_stays_refused():
    pid = os.getpid()
    assert scan_gateway_lifecycle(f"kill -9 {pid}", gateway_pid=pid)[0] is True


@pytest.mark.parametrize(
    "command",
    [
        "ssh localhost 'systemctl restart hermes-gateway'",
        "ssh 127.0.0.1 'hermes gateway restart'",
        "ssh [::1] 'systemctl restart hermes-gateway'",
        "ssh 0.0.0.0 'hermes gateway stop'",
        "ssh nogg@localhost 'systemctl kill -s TERM hermes-gateway'",
    ],
)
def test_local_target_over_ssh_stays_refused(command):
    assert scan_gateway_lifecycle(command)[0] is True


def test_local_hostname_target_stays_refused():
    host = socket.gethostname()
    assert scan_gateway_lifecycle(f"ssh {host} 'systemctl restart hermes-gateway'")[0] is True


@pytest.mark.parametrize(
    "command",
    [
        "ssh pc2 'systemctl restart hermes-gateway'; systemctl restart hermes-gateway",
        "systemctl stop hermes-gateway && ssh pc2 'echo ok'",
        "ssh pc2 'systemctl restart hermes-gateway' && hermes gateway restart",
        "bash -c 'ssh pc2 \"systemctl restart hermes-gateway\"; systemctl stop hermes-gateway'",
        "echo 'ssh pc2 systemctl restart hermes-gateway'",
        "ssh -o ProxyCommand='hermes gateway restart' pc2 true",
        'ssh pc2 "$(systemctl restart hermes-gateway)"',
        'ssh pc2 "$(hermes gateway restart)"',
        "ssh pc2\\; systemctl restart hermes-gateway",
    ],
)
def test_local_lifecycle_beside_ssh_stays_refused(command):
    assert scan_gateway_lifecycle(command)[0] is True


def test_remote_command_substitution_inside_single_quotes_is_remote():
    assert scan_gateway_lifecycle("ssh pc2 'echo $(date); hermes gateway restart'") == (False, None)
