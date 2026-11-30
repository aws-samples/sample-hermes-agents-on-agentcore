# Third-Party Licenses

This repository uses the third-party software listed below. Each dependency is
licensed by its respective copyright holder under the identified license.

The complete, version-pinned dependency inventories are maintained in
`uv.lock`, `package-lock.json`, and `frontend/package-lock.json`. The license
text for each transitive dependency is distributed with that dependency.

## Python Runtime Dependencies

| Package | Version | License |
| --- | --- | --- |
| aws-opentelemetry-distro | 0.18.0 | Apache-2.0 |
| boto3 | 1.43.97 | Apache-2.0 |
| FastAPI | 0.141.1 | MIT |
| httpx | 0.28.1 | BSD-3-Clause |
| Mangum | 0.19.0 | MIT |
| PyJWT | 2.14.0 | MIT |
| Uvicorn | 0.53.0 | BSD-3-Clause |

## Infrastructure Dependencies

| Package | Version | License |
| --- | --- | --- |
| @types/node | 24.13.5 | MIT |
| aws-cdk | 2.1142.0 | Apache-2.0 |
| aws-cdk-lib | 2.270.0 | Apache-2.0 |
| cdk-nag | 2.38.2 | Apache-2.0 |
| constructs | 10.8.1 | Apache-2.0 |
| tsx | 4.23.13 | MIT |
| TypeScript | 5.9.3 | Apache-2.0 |

## Frontend Dependencies

| Package | Version | License |
| --- | --- | --- |
| @types/react | 19.3.0 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @tailwindcss/vite | 4.3.5 | MIT |
| class-variance-authority | 0.7.1 | Apache-2.0 |
| clsx | 2.1.1 | MIT |
| lucide-react | 0.468.0 | ISC |
| React | 19.3.0 | MIT |
| React DOM | 19.3.0 | MIT |
| radix-ui | 1.8.1 | MIT |
| react-markdown | 10.1.0 | MIT |
| remark-gfm | 4.0.1 | MIT |
| tailwindcss | 4.3.5 | MIT |
| tailwind-merge | 3.7.0 | MIT |
| tw-animate-css | 1.4.0 | MIT |
| TypeScript | 5.9.3 | Apache-2.0 |
| Vite | 7.3.6 | MIT |

The checked-in shadcn/ui component source is MIT licensed; its copyright notice and
license are preserved in `frontend/src/components/ui/LICENSE`.

## Vendored diagnostics

`runtime/vendor/snapprofile.py` comes from `agentcore-v2-snapshot-study` commit
`6138c7440f9dc1e46e5275736afd403e74e83d5e` under MIT-0. Source checksum and license
text are recorded in `runtime/vendor/SOURCES.md`.
