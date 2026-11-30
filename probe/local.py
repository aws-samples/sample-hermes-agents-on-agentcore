"""Fixed local smoke sequence. Container storage is NOT evidence of EFS persistence."""

import json
from uuid import uuid4

from probe.server import Request, diagnose


def main() -> int:
    marker = str(uuid4())
    runs = []
    for agent, operation in [('a', 'write'), ('b', 'write'), ('a', 'read')]:
        report = diagnose(Request(agent=agent, operation=operation,
                                  marker=marker if agent == 'a' else marker + '-b'))
        runs.append({'agent': agent, 'operation': operation, 'report': report})
    evidence = {
        'environment': 'local container; not AgentCore or cross-session EFS qualification',
        'passed': all(run['report']['passed'] for run in runs),
        'runs': runs,
    }
    print(json.dumps(evidence, indent=2))
    return 0 if evidence['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
