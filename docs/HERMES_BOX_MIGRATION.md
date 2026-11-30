# Hermes on Strands Box: implementation and qualification plan

## Scope and invariants

Move the production Hermes worker to Strands Box while retaining the portal API,
verified Cognito identity, per-conversation state, immutable checkpoints, durable
runs, and fixed-model/output-limit broker. The previously accepted nested-user-
namespace difference remains documented; it is not silently counted as protection.

The runtime image will select Box by default. An explicit bubblewrap configuration
remains available for comparison/rollback, never as an automatic fallback when Box
fails. No application code, credential, or storage grant comes from request text.
The agent receives only its workspace, shared skills/memory, and private local state.

## Network and tool execution

Box owns outbound mediation. Public IPv4 HTTPS remains allowed; private networks,
metadata, IPv6 and other ports stay denied. Model requests go to one synthetic
origin routed to the trusted loopback broker. The broker retains model selection,
body-size, allowed-parameter, output-token and streaming checks. Raw AWS credentials
stay outside the sandbox. The supervisor HTTP listener is never an allowed backend.

Both direct filesystem grants and mediated Shell/Python policies must be restricted;
one cannot substitute for the other. No parent of another tenant's files or the
private Box state directory may be granted. Canonical paths are selected from trusted
configuration and verified directory descriptors, with no symlinks in their ancestry.

## Cold-start strategy

Vendor the unmodified `snapprofile.py` library from the sibling
`agentcore-v2-snapshot-study` repository with its source revision and SHA-256.
It measures cold/restore work; it does not itself create snapshots or guarantee
restore callbacks. Instrument the actual worker bootstrap/turn and background run,
not just the HTTP endpoint that acknowledges a run.

Actual optimizations are precompiled Python bytecode, disabling automatic dependency
repairs of the immutable agent environment, seeding known public metadata
for the pinned Sonnet 4.6 alias to avoid synchronous first-turn discovery, disabling
unused auxiliary conversation-title generation (the portal supplies its own labels), and an optional, bounded,
identity-free warmup of immutable code/library pages. Hermes imports happen only
inside Box. Retain selected immutable file mappings in the trusted supervisor for
V2 snapshots; never preload tenant files, checkpoints, live model connections,
tokens, run reservations or user identities. Keep the existing persistent worker
reuse between turns. The V2 platform selection is an explicit deployment option.

Profiling is opt-in, because the upstream library emits file paths and process
metadata. Raw profiler records must never enter the browser event stream or the
JSONL worker protocol. No authorization or credential refresh relies on its
heuristic `on_restore` callback. Cold-start claims require measured results, and
local process timings must not be presented as managed AgentCore restore timings.

## Configuration

`HERMES_DISABLE_LAZY_INSTALLS=1` is enforced inside the adapter and Box environment.
Profiling found that the pinned Hermes Bedrock adapter's import tries to repair its
exact boto3 version even though this platform uses the Anthropic broker protocol.
That repair cannot mutate the read-only `/opt/venv` and was spending roughly eight
seconds in the first turn. Optional dependencies must be installed into the image;
this does not prevent an explicitly requested terminal command from installing into
an allowed workspace or private home directory.

The image defaults to `AGENT_SANDBOX=box`. CDK also sets it explicitly and accepts
`-c agentSandbox=bubblewrap` for a deliberate rollback/comparison. A Box launch error
never switches backends. Both the source launcher and the deployed image default to Box.

`-c runtimePlatformVersion=V2` opts into the managed snapshot platform and enables
`SNAPSHOT_WARMUP=1`. Omission preserves the existing platform setting and disables
the extra preload work. The `32` MiB mapping budget is exposed as
`SNAPSHOT_WARMUP_MB` in the image; its implementation rejects budgets above 128 MiB.
The service must support/authorize V2 for this deployment. Warming runs during
application startup, before readiness, and is equivalent to import-time preparation;
it does not depend on a heuristically detected restore or an unverified hook API.

`-c snapshotProfiling=true` enables `SNAPPROFILE=1` for diagnostics. Leave it off for
normal operation. Worker records go to stderr (never JSONL/stdout protocol); supervisor
records go to its log. The configured two measurement boundaries are constructor/
first turn for the worker, and complete executions for the supervisor. Interpret
these as different processes/measurements, not identical consecutive user turns.

The Box network policy is generated in `runtime/box_sandbox.py`:

- Only intercepted HTTPS over port 443; resolved IPv6 is forbidden.
- Non-global IPv4 ranges, multicast and Azure WireServer are denied explicitly.
- Only `model.box.invalid` can route to the fixed loopback model backend, and only
  intercepted `POST /v1/messages` with at most 2 MiB is permitted for that origin.
- Fixed model, allowed JSON fields, output cap and streaming remain enforced by
  the trusted Python broker, not by policy string matching.
- Shell/Monty/MCP policy actions remain default-denied. Hermes uses native bash and
  Python with explicit executable grants; arbitrary native code inside the granted
  workspace remains possible by design. All descendants inherit Box containment.

Box preserves host path names. `AgentConfig` now receives validated absolute state,
workspace, skills and memory paths rather than assuming `/state` and `/shared` mounts.
The adapter's memory guidance is generated from those paths. Ancestors are never
workload-writable; Box independently pins and verifies the selected objects. Existing
ledger files are masked with native deny mounts, not exposed read/write.

The gateway checks addresses it resolves/dials; unlike the old Python proxy it does
not prove that every DNS answer is public in advance. IPv4 is preferred in the image's
resolver policy so dual-stack sites need not select a forbidden IPv6 address first.
Clients that ignore proxy configuration cannot bypass containment, but their requests
will fail rather than being transparently rerouted.

## Local verification commands

```sh
docker buildx build --platform linux/arm64 --load -f runtime/Dockerfile -t hermes-box .
docker run --rm --platform linux/arm64 \
  --security-opt seccomp=unconfined --security-opt systempaths=unconfined \
  -v "$PWD/scripts:/app/scripts:ro" hermes-box python -m scripts.local_runtime_smoke
docker run --rm --platform linux/arm64 \
  --security-opt seccomp=unconfined --security-opt systempaths=unconfined \
  -v "$PWD/scripts:/app/scripts:ro" hermes-box python -m scripts.box_runtime_smoke
docker run --rm --network none --platform linux/arm64 \
  --security-opt seccomp=unconfined --security-opt systempaths=unconfined \
  -e SNAPPROFILE=1 -v "$PWD/scripts:/app/scripts:ro" \
  -v "$PWD/benchmarks:/app/benchmarks:ro" hermes-box \
  python -m benchmarks.box_coldstart --trials 3 > .deployment/hermes-box-profile.log 2>&1
uv run python runtime/vendor/snapprofile.py analyze .deployment/hermes-box-profile.log
```

The Docker switches relax **outer local Docker** restrictions to exercise the nested
sandbox; they are not production recommendations. Do not pass host AWS credentials
or mount personal home directories for these deterministic checks. To measure warming,
add `-e SNAPSHOT_WARMUP=1` to the benchmark command. The sampler intentionally does not
claim an image-cold disk or a managed snapshot restore. `snapprofile` may classify EFS
and other non-memory filesystems as image I/O; do not infer remote-storage latency from
its cold-image heuristic. Its non-root residency estimates are approximate.

## Acceptance checks

1. Unit tests cover generated grants/policies, input validation, failure cleanup,
   private/shared state paths, and profiler lifecycle/disabled behavior.
2. A real ARM64 container runs Hermes through Box with a deterministic model broker,
   exercises shell/file tools, verifies token limits, persists/restores a checkpoint,
   and keeps sibling/control files and credentials unreachable.
3. Record baseline versus Box bootstrap/first-turn timings without external model
   variance. Verify a profile can be analyzed with the vendored library.
4. Verify warmup is idempotent, contains no tenant state, and enforces a retained-
   memory budget. Compare enabled/disabled results honestly.
5. Managed V2/snapshot and production rollout require separate deployment evidence;
   implementation and local tests alone do not authorize replacing the live runtime.

## Status

Implemented and verified in the ARM64 container. The live Hermes runtime has not
been redeployed by this change; managed V2 restore latency and EFS behavior under
this complete Hermes configuration still require staged cloud qualification.

### Local measurements

Three trials per configuration, Docker ARM64 with networking disabled and a
deterministic local model. These measurements include worker launch, Hermes
initialization, model/tool handling and checkpoint work inside an already-running
container. They exclude AgentCore microVM creation and are **not snapshot-restore
measurements**. The development host's image pages were not forcibly evicted.

| Configuration | Fresh worker median | Reused worker median | Restart + checkpoint median |
| --- | ---: | ---: | ---: |
| Original bubblewrap baseline | 10,029.52 ms | 25.85 ms | 9,873.02 ms |
| Box before dependency-startup optimization | 9,397.53 ms | 25.70 ms | 9,265.60 ms |
| Box with startup optimizations | 1,538.15 ms | 30.27 ms | 1,365.05 ms |
| Same Box image, immutable-page warmup enabled | 1,475.20 ms | 30.19 ms | 1,353.20 ms |

The main measured improvement is removing unsuccessful automatic dependency repair,
not a demonstrated benefit from snapshot warming. Warmup retained 29,505,899 bytes
(984 files, below the 32 MiB cap) and cost 1,057 ms once before the trial sequence.
The small warmed/unwarmed timing difference is not sufficient to claim a statistically
established speedup. The mappings are intended to reduce V2 post-restore file fetches;
that effect needs managed-runtime measurement.

`snapprofile` identified `agent.bedrock_adapter` import at approximately 7.8 seconds
before the repair gate was disabled. In the final profiled container run, the first
Hermes turn no longer exhibited that delay, and no source-compilation warning was
reported after precompiling the standard library as well as the agent environment.
Its report also misclassifies the local conversation database on overlay storage as
image data; do **not** warm or copy tenant databases into a shared snapshot.

Evidence files (local, ignored by Git): `.deployment/hermes-bwrap-benchmark.log`,
`hermes-box-benchmark.log`, `hermes-box-final-benchmark.log`,
`hermes-box-warmed-benchmark.log`, `hermes-box-final-profile.log`, and
`hermes-box-final-security.log`. The security smoke passed native file isolation,
credential absence, direct network and metadata denial, proxy metadata denial,
model-path restriction, output cap, public HTTPS, checkpoint recovery and descendant
termination. The explicit bubblewrap rollback also passed its real Hermes smoke.
