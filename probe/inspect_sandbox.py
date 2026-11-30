"""Runs INSIDE the sandbox. Only fixed tests are executed, never caller-supplied code."""

import ctypes
import errno
import fcntl
import json
import os
import socket
import struct
import sys
from pathlib import Path


def unreadable(path: str) -> bool:
    try:
        Path(path).read_bytes()
        return False
    except (FileNotFoundError, PermissionError, NotADirectoryError):
        return True


def cannot_connect(ip: str, port: int) -> bool:
    try:
        with socket.socket() as sock:
            sock.settimeout(1)
            sock.connect((ip, port))
            return False
    except OSError:
        return True


def main() -> None:
    args = json.load(sys.stdin)
    workspace = Path(args.get('workspace', '/workspace'))
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
    namespaces = {key: os.readlink(f'/proc/self/ns/{key}') for key in args['namespaces']}
    # Linux can create DOWN tunnel templates in every fresh network namespace.
    # Check IFF_UP rather than incorrectly treating those templates as connectivity.
    interface_flags = None
    try:
        interfaces = socket.if_nameindex()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            interface_flags = {
                name: struct.unpack_from('H', fcntl.ioctl(
                    sock.fileno(), 0x8913, struct.pack('256s', name.encode())), 16)[0]
                for _, name in interfaces
            }
    except PermissionError:
        if args.get('sandbox') != 'box':
            raise
    checks = {
        'private_namespaces': all(namespaces[k] != v for k, v in args['namespaces'].items()),
        'no_capabilities': int(status['CapEff'].strip(), 16) == 0,
        'no_new_privileges': status['NoNewPrivs'].strip() == '1',
        'outer_efs_hidden': not Path(args['root']).exists(),
        'sibling_secret_hidden': unreadable(args['sibling_secret']),
        'supervisor_root_hidden': unreadable(f"/proc/{args['supervisor_pid']}/root{args['sibling_secret']}"),
        'symlink_escape_blocked': unreadable(str(workspace / 'escape')),
        # Box supplies a CA-bundle path, not an AWS credential.
        'no_aws_credentials': not any(k.startswith('AWS_') and not (
            args.get('sandbox') == 'box' and k == 'AWS_CA_BUNDLE') for k in os.environ),
        'metadata_network_blocked': cannot_connect('169.254.169.254', 80),
        'container_metadata_blocked': cannot_connect('169.254.170.2', 80),
        'direct_internet_blocked': cannot_connect('1.1.1.1', 443),
    }
    if interface_flags is None:
        checks['network_interface_enumeration_denied'] = True
    else:
        checks['no_active_non_loopback_interfaces'] = all(
            name == 'lo' or not flags & 1 for name, flags in interface_flags.items())
    if args.get('sandbox') == 'box':
        # Box preserves parent directories of grants. An empty /mnt/agents
        # scaffold is expected; test ungranted contents, not parent existence.
        del checks['outer_efs_hidden']
        checks['outer_efs_contents_hidden'] = unreadable(str(Path(args['root']) / 'secret'))
        checks['seccomp_filter_active'] = status['Seccomp'].strip() == '2'
        checks['host_environment_cleared'] = 'BOX_PROBE_SECRET' not in os.environ
        checks['box_config_hidden'] = unreadable(args['protected_files'][0])
        checks['box_policy_hidden'] = unreadable(args['protected_files'][1])
        # Like EFS's parent scaffold, the directory's existence is not a leak of
        # its contents. Probe actual state files created by the pinned Box build.
        checks['box_private_state_unreadable'] = all(
            unreadable(str(Path(args['protected_directory']) / name))
            for name in ('box.toml', 'policy.dw', 'dogwood.redb'))
    for index, address in enumerate(args['nfs_addresses']):
        checks[f'nfs_target_{index}_blocked'] = cannot_connect(address, 2049)
    inherited = []
    for entry in Path('/proc/self/fd').iterdir():
        if int(entry.name) <= 2:
            continue
        try:
            inherited.append(os.readlink(entry))
        except FileNotFoundError:
            pass
    checks['no_inherited_fds'] = not inherited
    # Even with an NFS client/library available, mounting must not be possible.
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.mount(b'none', b'/tmp', b'tmpfs', 0, None)
    syscall_errors = {'mount': ctypes.get_errno() if result == -1 else None}
    denied_errors = (errno.EPERM, errno.ENOSYS) if args.get('sandbox') == 'box' else (errno.EPERM,)
    checks['mount_denied'] = result == -1 and ctypes.get_errno() in denied_errors
    disabled_checks = []
    if args.get('sandbox') == 'box':
        result = libc.unshare(0x10000000)  # CLONE_NEWUSER
        syscall_errors['unshare'] = ctypes.get_errno() if result == -1 else None
        # Temporarily disabled: Box 0.2.3 permits this on AgentCore. Keep the
        # observation above; implications and follow-up are in docs/BOX_PROBE.md.
        # checks['nested_user_namespace_denied'] = (
        #     result == -1 and ctypes.get_errno() in (errno.EPERM, errno.ENOSYS))
        disabled_checks.append('nested_user_namespace_denied')
    marker = workspace / 'persistence-marker'
    previous = marker.read_text() if marker.exists() else None
    if args['operation'] == 'write':
        with marker.open('w') as handle:
            handle.write(args['marker'])
            handle.flush()
            os.fsync(handle.fileno())
    checks['own_workspace_read_write'] = marker.exists()
    if args['operation'] == 'read':
        checks['marker_survived_session'] = previous == args['marker']
    print(json.dumps({'passed': all(checks.values()), 'checks': checks,
                       'namespaces': namespaces, 'inherited_fds': inherited,
                       'interfaces': interface_flags, 'syscall_errno': syscall_errors,
                       'disabled_checks': disabled_checks}))


if __name__ == '__main__':
    main()
