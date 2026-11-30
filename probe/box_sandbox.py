"""Fixed Box diagnostic workload; no caller-selected commands or policy."""

import json
import os
import signal
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from probe.sandbox import workspace_fd

BOX = '/opt/strands-box/box'
TIMEOUT = 60


def configuration(workspace: Path, private: Path) -> str:
    """Keep control state outside all workload grants. JSON strings are valid TOML strings."""
    inspector = Path(__file__).with_name('inspect_sandbox.py').resolve()
    return '\n'.join([
        'name = "isolation-probe"',
        f'box_dir = {json.dumps(str(private / "box"))}',
        f'policy = {json.dumps(str(private / "policy.dw"))}',
        '[agent]',
        f'command = {json.dumps([str(Path(sys.executable).resolve()), "-I", str(inspector)])}',
        f'workspace = {json.dumps(str(workspace))}',
        '[agent.env]',
        f'HOME = {json.dumps(str(private / "home"))}',
        'PATH = "/usr/local/bin:/usr/bin:/bin"',
        '[agent.filesystem]',
        # The recognized loader directory includes libffi, loaded by _ctypes.
        f'read = {json.dumps([sysconfig.get_path("stdlib"), "/usr/lib/aarch64-linux-gnu", str(workspace), str(private / "home")])}',
        f'read_file = {json.dumps([str(inspector)])}',
        f'write = {json.dumps([str(workspace), str(private / "home")])}',
        # Python loads extension modules after startup; they are not in the
        # executable's statically discovered dependency closure.
        f'exec = {json.dumps([str(Path(sysconfig.get_path("stdlib")) / "lib-dynload")])}',
        '',
    ])


def run(root: Path, agent_sub: str, payload: str) -> subprocess.CompletedProcess:
    # Validate the same identity/directory contract as bwrap, but DO NOT pass the
    # descriptor to Box or Python. This is a fixed-workload probe, not a replacement
    # for production's descriptor-pinned mount selection under concurrent mutation.
    with workspace_fd(root, agent_sub):
        workspace = root / agent_sub
        if workspace.resolve(strict=True) != workspace:
            raise ValueError('Box probe workspace must be canonical')
        with tempfile.TemporaryDirectory(prefix='box-probe-') as directory:
            private = Path(directory).resolve()
            (private / 'home').mkdir(mode=0o700)
            policy = private / 'policy.dw'
            policy.write_text(
                '// Native filesystem checks need no broker privileges.\n'
                '@id("probe_deny_all")\n'
                '@description("This isolation probe allows no broker operations.")\n'
                'forbid (principal, action, resource);\n'
            )
            config = private / 'box.toml'
            config.write_text(configuration(workspace, private))
            args = json.loads(payload)
            args.update(workspace=str(workspace), sandbox='box',
                        protected_files=[str(config), str(policy)],
                        protected_directory=str(private / 'box' / 'private'))
            command = [BOX, 'run', '--config', str(config)]
            # A separate group lets a timeout terminate Box AND its helpers before
            # deleting trusted state. Never retry uncontained or through bwrap.
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, close_fds=True,
                                  env={**os.environ, 'BOX_PROBE_SECRET': 'synthetic-host-only'},
                                  start_new_session=True) as process:
                try:
                    stdout, stderr = process.communicate(json.dumps(args), timeout=TIMEOUT)
                except BaseException:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.communicate()
                    raise
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
