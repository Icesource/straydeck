"""Read-only Card display activity from its main Driver and auxiliary forks.

The main Driver retains its own Turn state. This projection never writes it or
includes child Cards; revisions cover every retained fork, including ended ones.
"""
from collections import defaultdict


def forks_by_card(con, card_ids):
    ids = list(dict.fromkeys(card_ids))
    out = defaultdict(list)
    if not ids or not con.execute("SELECT 1 FROM sqlite_master WHERE name='fork_sessions'").fetchone():
        return out
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        for row in con.execute(
                'SELECT card_id,id,phase,reason,ended,revision,updated_at FROM fork_sessions '
                'WHERE card_id IN (' + ','.join('?' for _ in batch) + ')', batch):
            out[row['card_id']].append(dict(row))
    return out


def project(card, forks):
    main = card.get('agent_activity')
    phase, reason, since = main, card.get('activity_reason'), card.get('activity_since')
    rank = {'running': 3, 'done_unread': 2, 'needs_user': 1, 'idle': 0}
    if card.get('work_state') == 'active' and not card.get('deleted_at'):
        for row in forks:
            if row['ended'] or row['reason'] == 'user_ending':
                continue
            candidate = row['phase']
            if candidate == 'starting':
                candidate = 'running'
            elif candidate == 'failed':
                candidate = 'needs_user'
            if rank.get(candidate, -1) > rank.get(phase, -1):
                phase, reason, since = candidate, row['reason'], row['updated_at']
    else:
        phase, reason, since = None, None, None
    return {'display_activity': phase, 'display_reason': reason, 'display_since': since,
            'activity_revision': int(card.get('revision') or 0) + sum(int(r['revision']) for r in forks)}
