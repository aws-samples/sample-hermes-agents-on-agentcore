import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { ArrowLeft, Plus, RefreshCw, Save, ShieldCheck, Trash2, UserPlus, UsersRound } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Checkbox } from '@/components/ui/checkbox';
import { NativeSelect } from '@/components/ui/native-select';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { ConfirmationDialog, type Confirmation } from '@/components/ConfirmationDialog';

type Team = { id: string; name: string; created_at: number };
type ManagedUser = { username: string; sub: string; email: string; team_ids: string[]; enabled: boolean; status: string; admin: boolean; kind: 'human' | 'agent'; agent_id?: string; agent_name?: string; created_by?: string; created_by_email?: string; security_test_mode?: boolean };

async function request<T>(path: string, method = 'GET', body?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api/admin' + path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined, signal,
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({ detail: 'Request failed' }));
    throw new Error(result.detail ?? 'Request failed');
  }
  return response.status === 204 ? undefined as T : response.json();
}

const sortTeams = (items: Team[]) => [...items].sort((a, b) => a.name.localeCompare(b.name));
const sortUsers = (items: ManagedUser[]) => [...items].sort((a, b) => a.email.localeCompare(b.email));
const errorMessage = (value: unknown) => value instanceof Error ? value.message : 'Request failed';

export function AdminPortal({ currentUsername, onClose, onChanged }: {
  currentUsername: string; onClose: () => void; onChanged: () => void;
}) {
  const [teams, setTeams] = useState<Team[]>([]);
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [tab, setTab] = useState<'users' | 'teams'>('users');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [teamsLoading, setTeamsLoading] = useState(true);
  const [usersLoading, setUsersLoading] = useState(true);
  const [teamsError, setTeamsError] = useState('');
  const [usersError, setUsersError] = useState('');
  const [pending, setPending] = useState(false);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const pendingAction = useRef(false);
  const teamsRequest = useRef<AbortController | null>(null);
  const usersRequest = useRef<AbortController | null>(null);
  const [teamName, setTeamName] = useState('');
  const [email, setEmail] = useState('');
  const [newUserTeams, setNewUserTeams] = useState<string[]>([]);
  const teamId = useRef(crypto.randomUUID());

  async function loadTeams() {
    if (teamsRequest.current) return;
    const controller = new AbortController();
    teamsRequest.current = controller;
    setTeamsLoading(true); setTeamsError('');
    try {
      const nextTeams = await request<Team[]>('/teams', 'GET', undefined, controller.signal);
      if (controller.signal.aborted) return;
      setTeams(sortTeams(nextTeams));
      setNewUserTeams(current => {
        const remaining = current.filter(id => nextTeams.some(team => team.id === id));
        return remaining.length ? remaining : nextTeams.slice(0, 1).map(team => team.id);
      });
    } catch (value) {
      if (!controller.signal.aborted) setTeamsError(errorMessage(value));
    } finally {
      if (!controller.signal.aborted) { teamsRequest.current = null; setTeamsLoading(false); }
    }
  }

  async function loadUsers() {
    if (usersRequest.current) return;
    const controller = new AbortController();
    usersRequest.current = controller;
    setUsersLoading(true); setUsersError('');
    try {
      const nextUsers = await request<ManagedUser[]>('/users', 'GET', undefined, controller.signal);
      if (!controller.signal.aborted) setUsers(sortUsers(nextUsers));
    } catch (value) {
      if (!controller.signal.aborted) setUsersError(errorMessage(value));
    } finally {
      if (!controller.signal.aborted) { usersRequest.current = null; setUsersLoading(false); }
    }
  }

  useEffect(() => {
    void loadTeams(); void loadUsers();
    return () => {
      teamsRequest.current?.abort(); usersRequest.current?.abort();
      teamsRequest.current = null; usersRequest.current = null;
    };
  }, []);

  const run = async (action: () => Promise<unknown>, message: string) => {
    if (pendingAction.current) return;
    pendingAction.current = true;
    setPending(true); setError(''); setNotice('');
    try { await action(); setNotice(message); }
    catch (value) { setError(errorMessage(value)); }
    finally {
      // Even a failed multi-step mutation may have changed membership server-side.
      onChanged(); pendingAction.current = false; setPending(false);
    }
  };
  const selected = (event: ChangeEvent<HTMLSelectElement>) =>
    [...event.target.selectedOptions].map(option => option.value);
  const edit = (username: string, values: Partial<ManagedUser>) =>
    setUsers(items => items.map(item => item.username === username ? { ...item, ...values } : item));
  const saveTeam = (team: Team) => setTeams(items => sortTeams([
    ...items.filter(item => item.id !== team.id), team,
  ]));

  function addTeam(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const team = await request<Team>('/teams', 'POST', { id: teamId.current, name: teamName.trim() });
      saveTeam(team);
      setNewUserTeams(current => current.length ? current : [team.id]);
      teamId.current = crypto.randomUUID(); setTeamName('');
    }, 'Team created.');
  }
  function invite(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const user = await request<ManagedUser>('/users', 'POST', {
        email: email.trim(), team_ids: newUserTeams, admin: false,
      });
      setUsers(items => sortUsers([...items.filter(item => item.username !== user.username), user]));
      setEmail('');
    }, 'Invitation sent by Cognito.');
  }
  function saveUser(user: ManagedUser) {
    const transfer = user.kind === 'agent';
    const save = () => void run(async () => {
      const updated = await request<ManagedUser>(`/users/${encodeURIComponent(user.username)}`, 'POST', {
        team_ids: user.team_ids, admin: user.admin, enabled: user.enabled, confirm_agent_transfer: transfer,
      });
      // Mutation responses contain live account fields; retain the agent's display metadata.
      edit(user.username, updated);
    }, 'Identity updated.');
    if (transfer) setConfirmation({
      title: 'Transfer this agent?', actionLabel: 'Transfer agent', onConfirm: save,
      returnFocus: document.activeElement as HTMLElement,
      description: 'Its shared workspace and skills become accessible to the new team. Conversations remain private to their owners, who must still share the agent’s team.',
    });
    else save();
  }
  function deleteUser(user: ManagedUser) {
    setConfirmation({
      title: `Delete ${user.email}?`, description: 'This removes the user. Team agents remain.',
      returnFocus: document.activeElement as HTMLElement,
      actionLabel: 'Delete user', onConfirm: () => void run(async () => {
      await request(`/users/${encodeURIComponent(user.username)}`, 'DELETE');
      setUsers(items => items.filter(item => item.username !== user.username));
      }, 'User deleted.'),
    });
  }

  const loading = tab === 'users' ? usersLoading : teamsLoading;
  const loadError = tab === 'users' ? usersError : teamsError;
  return <section className="admin-portal">
    <header className="admin-header"><div><Button variant="ghost" size="sm" className="back" disabled={pending} onClick={onClose}><ArrowLeft size={16}/> Back to workspace</Button><p className="eyebrow">ADMINISTRATION / COGNITO</p><h1>Teams without<br/>security bridges.</h1></div><ShieldCheck size={48}/></header>
    <Tabs value={tab} onValueChange={value => setTab(value as 'users' | 'teams')}>
    <div className="admin-tabs-bar">
      <TabsList aria-label="Administration sections">
        <TabsTrigger value="users">Identities <Badge variant="secondary">{usersLoading ? '…' : users.length}</Badge></TabsTrigger>
        <TabsTrigger value="teams">Teams <Badge variant="secondary">{teamsLoading ? '…' : teams.length}</Badge></TabsTrigger>
      </TabsList>
      <Button variant="outline" size="sm" disabled={loading || pending} onClick={() => void (tab === 'users' ? loadUsers() : loadTeams())}><RefreshCw size={13}/> Refresh {tab === 'users' ? 'identities' : 'teams'}</Button>
    </div>
    {error && <p className="error" role="alert">{error}</p>}{notice && <p className="notice" role="status">{notice}</p>}
    {loadError && <p className="error" role="alert">{loadError}</p>}
    {tab === 'users' && teamsError && <p className="error" role="alert">Teams could not load: {teamsError}. Retry from the Teams tab.</p>}
    {loading && <p className="notice" role="status">Loading {tab === 'users' ? 'identities' : 'teams'}…</p>}
    {pending && <p className="notice" role="status">Saving changes…</p>}
    <fieldset className="admin-controls" disabled={pending || loading || teamsLoading || !!teamsError || !!loadError}>
      <TabsContent value="users"><div className="admin-content">
        <form className="admin-create" onSubmit={invite}>
          <div><UserPlus size={20}/><h2>Invite a teammate</h2><p>Humans can belong to several teams. Cognito emails a temporary password.</p></div>
          <Label htmlFor="invite-email">Email</Label><Input id="invite-email" type="email" value={email} onChange={event => setEmail(event.target.value)} required placeholder="name@company.com"/>
          <Label htmlFor="invite-teams">Teams</Label><NativeSelect id="invite-teams" multiple value={newUserTeams} onChange={event => setNewUserTeams(selected(event))} required>{teams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}</NativeSelect><small>Hold Command/Ctrl to choose multiple.</small>
          <Button type="submit" className="mt-4 w-full" disabled={!teams.length || !newUserTeams.length}>Send invitation</Button>
        </form>
        <div className="admin-list" aria-busy={usersLoading}>
          <div className="admin-list-head"><span className="inline-flex items-center gap-2"><UsersRound size={17}/> COGNITO IDENTITIES</span><span>TEAM MEMBERSHIP</span><span>ACCESS</span><span/></div>
          {!usersLoading && !usersError && !users.length && <p className="notice">No identities yet.</p>}
          {users.map(user => <div className="admin-user" key={user.username}>
            <div className="identity-summary"><strong>{user.kind === 'agent' ? user.agent_name || 'Unmapped agent' : user.email || user.username}</strong><small>{user.kind} · {user.status.toLowerCase().replaceAll('_', ' ')}{user.security_test_mode ? ' · security test mode' : ''}{user.username === currentUsername ? ' · you' : ''}</small>{user.kind === 'agent' && <><code title="Cognito username">{user.username}</code><small>Agent ID: {user.agent_id || 'mapping unavailable'}</small><small>Created by: {user.created_by_email || user.created_by || 'unknown'}</small></>}</div>
            <NativeSelect multiple={user.kind === 'human'} aria-label={`Teams for ${user.agent_name || user.email || user.username}`} value={user.kind === 'human' ? user.team_ids : user.team_ids[0] ?? ''} onChange={event => edit(user.username, { team_ids: selected(event) })}>{teams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}</NativeSelect>
            <div className="access-checks"><Label><Checkbox checked={user.admin} disabled={user.kind === 'agent' || user.username === currentUsername} onCheckedChange={checked => edit(user.username, { admin: checked === true })}/> Admin</Label><Label><Checkbox checked={user.enabled} disabled={user.username === currentUsername} onCheckedChange={checked => edit(user.username, { enabled: checked === true })}/> Enabled</Label></div>
            <div className="row-actions"><Button variant="outline" size="icon-sm" aria-label={`Save ${user.agent_name || user.email || user.username}`} disabled={!user.team_ids.length || (user.kind === 'agent' && user.team_ids.length !== 1)} onClick={() => saveUser(user)}><Save size={15}/></Button><Button variant="outline" size="icon-sm" className="text-destructive" aria-label={`Delete ${user.email || user.username}`} disabled={user.kind === 'agent' || user.username === currentUsername} onClick={() => deleteUser(user)}><Trash2 size={15}/></Button></div>
          </div>)}
        </div>
      </div></TabsContent><TabsContent value="teams"><div className="admin-content">
        <form className="admin-create" onSubmit={addTeam}><div><Plus size={20}/><h2>Create a team</h2><p>Each agent has one team. Humans may join several.</p></div><Label htmlFor="new-team-name">Team name</Label><Input id="new-team-name" value={teamName} onChange={event => setTeamName(event.target.value)} required placeholder="e.g. Product studio"/><Button type="submit" className="mt-4 w-full" disabled={!teamName.trim()}>Create team</Button></form>
        <div className="team-grid" aria-busy={teamsLoading}>
          {!teamsLoading && !teamsError && !teams.length && <p className="notice">No teams yet.</p>}
          {teams.map(team => <TeamCard team={team} key={team.id} onRun={run} onSave={saveTeam} onDelete={() => {
            setTeams(items => items.filter(item => item.id !== team.id));
            setNewUserTeams(ids => ids.filter(id => id !== team.id));
          }}/>)}</div>
      </div></TabsContent>
    </fieldset>
    </Tabs>
    <ConfirmationDialog confirmation={confirmation} onClose={() => setConfirmation(null)}/>
  </section>;
}

function TeamCard({ team, onRun, onSave, onDelete }: {
  team: Team; onRun: (action: () => Promise<unknown>, message: string) => Promise<void>;
  onSave: (team: Team) => void; onDelete: () => void;
}) {
  const [name, setName] = useState(team.name);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const deleteTrigger = useRef<HTMLButtonElement>(null);
  useEffect(() => { setName(team.name); }, [team.name]);
  return <><Card className="team-card"><div className="team-monogram">{team.name.charAt(0).toUpperCase()}</div><Label htmlFor={`team-name-${team.id}`}>Team name</Label><Input id={`team-name-${team.id}`} value={name} onChange={event => setName(event.target.value)} maxLength={80}/><small>{team.id}</small><div>
    <Button variant="outline" size="sm" disabled={!name.trim()} onClick={() => void onRun(async () => {
      const updated = await request<Team>(`/teams/${team.id}`, 'POST', { name: name.trim() });
      onSave(updated); setName(updated.name);
    }, 'Team renamed.')}><Save size={14}/> Save</Button>
    <Button ref={deleteTrigger} variant="outline" size="icon-sm" className="text-destructive" aria-label={`Delete ${team.name}`} onClick={() => setDeleteOpen(true)}><Trash2 size={14}/></Button>
  </div></Card><ConfirmationDialog onClose={() => setDeleteOpen(false)} confirmation={deleteOpen ? {
    title: `Delete ${team.name}?`, description: 'This action cannot be undone. Teams with members or agents cannot be deleted.',
    returnFocus: deleteTrigger.current,
    actionLabel: 'Delete team', onConfirm: () => void onRun(async () => {
      await request(`/teams/${team.id}`, 'DELETE'); onDelete();
    }, 'Team deleted.'),
  } : null}/></>;
}
