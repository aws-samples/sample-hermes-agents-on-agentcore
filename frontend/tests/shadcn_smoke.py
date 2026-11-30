"""Browser regression coverage with a mocked API; never contacts AWS or the live portal.

Run against Vite with: uv run --with playwright python frontend/tests/shadcn_smoke.py
"""

import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

TEAM = '11111111-1111-4111-8111-111111111111'
AGENT = '22222222-2222-4222-8222-222222222222'
USER = '33333333-3333-4333-8333-333333333333'
teams = [{'id': TEAM, 'name': 'Product studio', 'created_at': 1}]
agent = {
    'id': AGENT, 'name': 'Research companion', 'status': 'ready', 'created_at': 1,
    'team_id': TEAM, 'can_access': True, 'security_test_mode': False,
    'execution_mode': 'sequential', 'input_limit_value': 0,
    'input_limit_unit': 'tokens', 'max_output_tokens': 0,
}
user = {
    'sub': USER, 'username': 'operator', 'email': 'operator@example.test',
    'team_ids': [TEAM], 'teams': teams, 'admin': True,
}


def main():
    screenshots = Path('.deployment')
    screenshots.mkdir(exist_ok=True)
    writes = []
    errors = []
    agents = [agent.copy(), {**agent, 'id': 'unavailable', 'name': 'Other team',
                             'can_access': False}]
    identities = [{**user, 'kind': 'human', 'enabled': True, 'status': 'CONFIRMED'},
                  {**user, 'sub': 'other', 'username': 'other',
                   'email': 'teammate@example.test', 'kind': 'human', 'enabled': True,
                   'admin': False, 'status': 'CONFIRMED'},
                  {**user, 'sub': AGENT, 'username': 'agent', 'kind': 'agent',
                   'email': 'agent@example.test', 'enabled': True, 'admin': False,
                   'status': 'CONFIRMED', 'agent_name': agent['name'], 'agent_id': AGENT}]

    def screenshot(page, name):
        # Radix exit/enter transitions keep portals mounted briefly. Wait for
        # finite animations rather than capturing an intermediate visual state.
        page.evaluate('''async () => {
          await Promise.all(document.getAnimations()
            .filter(a => a.effect?.getTiming().iterations !== Infinity)
            .map(a => a.finished.catch(() => {})));
        }''')
        page.screenshot(path=str(screenshots / name), full_page=True)

    def route_api(route):
        request = route.request
        path = urlsplit(request.url).path
        body = request.post_data_json if request.post_data else None
        if request.method != 'GET':
            writes.append((request.method, path, body))
        if path == '/api/me':
            data = user
        elif path == '/api/agents' and request.method == 'POST':
            data = {**agent, **body}
            agents.insert(0, data)
        elif path == '/api/agents':
            data = agents
        elif path.endswith('/settings'):
            data = {**agents[0], **body}
        elif path.endswith('/conversations'):
            data = []
        elif path.endswith('/files'):
            data = [{'name': 'notes.md', 'directory': False, 'size': 12}]
        elif path == '/api/admin/teams' and request.method == 'POST':
            data = {**body, 'created_at': 1}
        elif path == '/api/admin/teams':
            data = teams
        elif path == '/api/admin/users':
            data = identities
        elif path.startswith('/api/admin/users/') and request.method == 'POST':
            data = {**identities[-1], **body}
        elif path.startswith('/api/admin/') and request.method == 'DELETE':
            route.fulfill(status=204)
            return
        else:
            raise AssertionError(f'Unexpected API call: {request.method} {path}')
        route.fulfill(json=data)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/api/**', route_api)
        page.goto('http://127.0.0.1:5187')
        page.wait_for_load_state('networkidle')
        expect(page.get_by_role('heading', name='Research companion', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='Download notes.md')).to_be_visible()
        screenshot(page, 'shadcn-workspace-desktop.png')

        # The accessible Radix switch filters the directory without changing selection.
        page.get_by_role('switch', name='Available only').click()
        expect(page.get_by_role('switch', name='Available only')).to_be_checked()
        expect(page.get_by_role('button', name='Other team')).to_have_count(0)

        # Dialog focus, Escape, controlled inputs, checkbox and unchanged API payload.
        trigger = page.get_by_role('button', name='Create agent', exact=True)
        trigger.click()
        dialog = page.get_by_role('dialog', name='Give your agent a name.')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_label('Agent name')).to_be_focused()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()
        trigger.click()
        dialog.get_by_label('Agent name').fill('Design assistant')
        dialog.get_by_label('Execution mode').select_option('concurrent')
        dialog.get_by_role('checkbox', name='Security test mode').check()
        dialog.get_by_label('Input limit', exact=True).fill('2048')
        screenshot(page, 'shadcn-create-dialog.png')
        dialog.get_by_role('button', name='Create agent', exact=True).click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_role('heading', name='Design assistant', exact=True)).to_be_visible()
        payload = next(body for method, path, body in writes if path == '/api/agents')
        assert payload['security_test_mode'] is True
        assert payload['execution_mode'] == 'concurrent'
        assert payload['input_limit_value'] == 2048

        page.get_by_role('button', name='Agent settings', exact=True).click()
        settings = page.get_by_role('dialog', name='Design assistant')
        settings.get_by_label('Max output tokens').fill('1024')
        settings.get_by_role('button', name='Save settings').click()
        expect(settings).to_be_hidden()
        assert next(body for _, path, body in writes if path.endswith('/settings'))[
            'max_output_tokens'] == 1024

        page.get_by_role('button', name='Admin portal', exact=True).click()
        expect(page.get_by_role('tab', name='Identities')).to_be_visible()
        page.get_by_role('button', name='Delete teammate@example.test').click()
        confirmation = page.get_by_role('alertdialog', name='Delete teammate@example.test?')
        expect(confirmation).to_be_visible()
        assert not any(method == 'DELETE' for method, _, _ in writes)
        confirmation.get_by_role('button', name='Cancel').click()
        expect(confirmation).to_be_hidden()
        expect(page.get_by_role('button', name='Delete teammate@example.test')).to_be_focused()

        # Agent transfer still requires explicit confirmation; cancel does not submit.
        page.get_by_role('button', name='Save Research companion').click()
        transfer = page.get_by_role('alertdialog', name='Transfer this agent?')
        expect(transfer).to_be_visible()
        transfer.get_by_role('button', name='Cancel').click()
        screenshot(page, 'shadcn-admin-desktop.png')
        page.get_by_role('button', name='Save Research companion').click()
        transfer.get_by_role('button', name='Transfer agent', exact=True).click()
        expect(transfer).to_be_hidden()
        expect(page.get_by_text('Identity updated.', exact=True)).to_be_visible()
        assert next(body for method, path, body in writes
                    if path == '/api/admin/users/agent')['confirm_agent_transfer'] is True

        page.get_by_role('tab', name='Teams', exact=False).click()
        expect(page.get_by_role('heading', name='Create a team')).to_be_visible()
        page.get_by_label('Team name', exact=True).first.fill('Engineering')
        page.get_by_role('button', name='Create team', exact=True).click()
        expect(page.get_by_role('button', name='Delete Engineering')).to_be_visible()

        page.get_by_role('button', name='Back to workspace').click()
        page.set_viewport_size({'width': 390, 'height': 844})
        page.get_by_role('button', name='Create agent', exact=True).click()
        expect(page.get_by_role('dialog')).to_be_visible()
        screenshot(page, 'shadcn-mobile-dialog.png')
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        submit = page.get_by_role('dialog').get_by_role('button', name='Create agent', exact=True)
        submit.scroll_into_view_if_needed()
        bounds = submit.bounding_box()
        assert bounds and bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 844
        page.keyboard.press('Escape')
        screenshot(page, 'shadcn-workspace-mobile.png')
        assert not errors, errors

        login = browser.new_page(viewport={'width': 1440, 'height': 1000})
        login.route('**/api/me', lambda route: route.fulfill(status=401))
        login.goto('http://127.0.0.1:5187')
        login.wait_for_load_state('networkidle')
        expect(login.get_by_role('link', name='Enter your workspace')).to_have_attribute(
            'href', '/api/auth/login')
        screenshot(login, 'shadcn-login.png')
        browser.close()
    print(json.dumps({'passed': True, 'api_writes': len(writes), 'page_errors': errors}))


if __name__ == '__main__':
    main()
