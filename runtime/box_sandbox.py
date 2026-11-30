"""Strands Box launch configuration from trusted, descriptor-verified paths."""

import asyncio
import ipaddress
import json
import os
import stat
from pathlib import Path

BOX = '/opt/strands-box/box'
MODEL_HOST = 'model.box.invalid'
MODEL_URL = f'https://{MODEL_HOST}'
PYTHON = '/opt/venv/bin/python'
TOOLS = ('bash', 'dash', 'env', 'git', 'curl', 'rg', 'ls', 'cat', 'find', 'grep', 'sed',
         'awk', 'head', 'tail', 'wc', 'sort', 'uniq', 'cut', 'tr', 'date', 'printf',
         'mkdir', 'rmdir', 'cp', 'mv', 'rm', 'touch', 'chmod', 'readlink', 'realpath',
         'stat', 'du', 'df', 'basename', 'dirname', 'sleep', 'timeout', 'tar', 'gzip', 'tee')

# CPython 3.12.11 non-global IPv4 networks, plus multicast and Azure WireServer.
# Generate whole-octet patterns: Dogwood's ip4 field is a string, not an IP object.
DENIED_NETWORKS = ('0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8',
                   '169.254.0.0/16', '172.16.0.0/12', '192.0.0.0/24', '192.0.2.0/24',
                   '192.168.0.0/16', '198.18.0.0/15', '198.51.100.0/24',
                   '203.0.113.0/24', '224.0.0.0/4', '240.0.0.0/4')


async def terminate(process):
    """Let Box stop/reap its workload; tolerate a concurrent natural exit."""
    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


def denied_patterns():
    patterns = []
    for cidr in DENIED_NETWORKS:
        network = ipaddress.ip_network(cidr)
        bits = (network.prefixlen + 7) // 8 * 8
        subnets = [network] if bits == network.prefixlen else network.subnets(new_prefix=bits)
        for subnet in subnets:
            prefix = '.'.join(str(subnet.network_address).split('.')[:bits // 8])
            patterns.append(prefix + '.*')
    return tuple(patterns)


def network_policy(*, warmup=False):
    if warmup:
        return ('@id("warmup_deny_all")\n'
                '@description("Warmup has no network or mediated tool access.")\n'
                'forbid (principal, action, resource);\n')
    clauses = []
    for pattern in denied_patterns():
        clause = f'context.input.ip4 like {json.dumps(pattern)}'
        if pattern == '192.0.0.*':
            clause = f'({clause} && context.input.ip4 != "192.0.0.9" && context.input.ip4 != "192.0.0.10")'
        clauses.append(clause)
    clauses.append('context.input.ip4 == "168.63.129.16"')
    private = '\n    || '.join(clauses)
    return f'''// Native commands use Box containment; mediated Shell/Monty/MCP stay default-denied.
@id("https_connect")
permit (principal, action == Box::Action::"net:connect", resource)
when {{ context.input.port == 443 }};

@id("only_https")
@description("Only HTTPS on port 443 is available.")
forbid (principal, action == Box::Action::"net:connect", resource)
when {{ context.input.port != 443 }};

@id("no_ipv6")
@description("Only public IPv4 destinations are available.")
forbid (principal, action == Box::Action::"net:connect", resource)
when {{ context.input has ip6 }};

@id("model_backend_pinned")
@description("Model traffic must use the trusted local broker.")
forbid (principal, action == Box::Action::"net:connect", resource)
when {{ context.input.host == "{MODEL_HOST}" && context.input has ip4 && context.input.ip4 != "127.0.0.1" }};

@id("no_private_networks")
@description("Private, metadata, multicast and reserved destinations are blocked.")
forbid (principal, action == Box::Action::"net:connect", resource)
when {{ context.input has ip4 && ({private}) }}
unless {{ context.input.host == "{MODEL_HOST}" && context.input.port == 443 && context.input has ip4 && context.input.ip4 == "127.0.0.1" }};

@id("public_https_requests")
permit (principal, action == Box::Action::"http:request", resource)
when {{ context.input.host != "{MODEL_HOST}" && context.input.port == 443 && context.input.intercepted }};

@id("model_messages_only")
permit (principal, action == Box::Action::"http:request", resource)
when {{ context.input.host == "{MODEL_HOST}" && context.input.port == 443 && context.input.intercepted
    && context.input.method == "POST" && context.input.path == "/v1/messages"
    && context.input.body_bytes > 0 && context.input.body_bytes <= 2097152 }};
'''


def verify_directory(path, descriptor):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('Sandbox path must be canonical')
    info, pinned = path.stat(follow_symlinks=False), os.fstat(descriptor)
    if (not stat.S_ISDIR(info.st_mode)
            or (info.st_dev, info.st_ino) != (pinned.st_dev, pinned.st_ino)):
        raise ValueError('Sandbox path changed during selection')
    return path


def prepare(local, state, adapter, shared_paths=(), model_port=None, environment=None, *, preload=True):
    """Create one private Box. All arguments are supervisor-owned, never request text."""
    local, state = Path(local).resolve(), Path(state).resolve()
    config_dir = local / 'box-config'
    config_dir.mkdir(mode=0o700)
    policy = config_dir / 'policy.dw'
    warmup = model_port is None
    policy.write_text(network_policy(warmup=warmup))
    (state / 'home' / '.local' / 'bin').mkdir(parents=True, exist_ok=True)
    code = Path(__file__).parent.resolve()
    runtime_files = [code / name for name in
                     ('__init__.py', 'worker.py', 'contract.py', 'profiling.py')]
    runtime_files += [code / 'vendor' / '__init__.py', code / 'vendor' / 'snapprofile.py']
    reads = [Path('/usr/local/lib/python3.12'), Path('/usr/lib/aarch64-linux-gnu'),
             Path('/opt/venv'), Path('/opt/hermes'),
             Path('/etc/ssl'), adapter.source, state, *shared_paths]
    # A small native tool set avoids bypassing filesystem policy through Box's
    # trusted interpreters. The adapter removes Box's shell aliases from PATH.
    executables = {str(Path('/usr/bin', name).resolve()) for name in TOOLS
                   if Path('/usr/bin', name).is_file()}
    executables.update([str(Path('/usr/local/bin/python3.12').resolve()),
                        '/usr/local/lib/python3.12/lib-dynload', '/opt/venv', str(state)])
    if shared_paths:
        executables.add(str(shared_paths[0]))
    masks = []
    if shared_paths:
        for name in adapter.masked_skill_files:
            path = shared_paths[1] / name
            # A deny target must exist; do not overwrite an existing ledger.
            fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            os.close(fd)
            if not path.is_file() or path.is_symlink():
                raise ValueError('Invalid masked skill file')
            masks.append(str(path))
    env = {'HOME': str(state / 'home'),
           'PATH': '/opt/venv/bin:/usr/local/bin:/usr/bin:/bin',
           'HERMES_DISABLE_LAZY_INSTALLS': '1',
           'SANDBOX_BACKEND': 'box', 'AGENT_STATE': str(state),
           'AGENT_MODEL_URL': MODEL_URL, **(environment or {})}
    if warmup:
        env['WORKER_WARMUP'] = '1' if preload else 'preflight'
    else:
        env.update(AGENT_WORKSPACE=str(shared_paths[0]), AGENT_SHARED_SKILLS=str(shared_paths[1]),
                   AGENT_SHARED_AGENT=str(shared_paths[2]))
    lines = ['name = "hermes-warmup"' if warmup else 'name = "hermes-worker"',
             f'box_dir = {json.dumps(str(local / "box-state"))}',
             f'policy = {json.dumps(str(policy))}', '[agent]',
             f'command = {json.dumps([PYTHON, "-I", str(code / "worker.py")])}',
             f'workspace = {json.dumps(str(state if warmup else shared_paths[0]))}',
             '[agent.env]', *(f'{key} = {json.dumps(value)}' for key, value in env.items()),
             '[agent.filesystem]',
             f'read = {json.dumps([str(path) for path in reads if path.exists()])}',
             f'read_file = {json.dumps([str(path) for path in runtime_files])}',
             f'write = {json.dumps([str(state), *(str(path) for path in shared_paths)])}',
             f'exec = {json.dumps(sorted(executables))}',
             f'deny = {json.dumps(masks)}']
    if model_port is not None:
        if type(model_port) is not int or not 1 <= model_port <= 65535:
            raise ValueError('Invalid local model broker port')
        lines += ['[egress.model]', f'destinations = ["{MODEL_HOST}:443"]',
                  '[[egress.model.backends]]', f'url = "http://127.0.0.1:{model_port}"']
    config = config_dir / 'box.toml'
    config.write_text('\n'.join(lines) + '\n')
    return [BOX, 'run', '--config', str(config)]
