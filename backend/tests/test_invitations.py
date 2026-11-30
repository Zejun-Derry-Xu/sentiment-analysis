from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app


def invitation(**changes):
    return {"title": "Games on Red Square", "description": "Bring a friend and join us for board games.",
            "category": "Social", "location": "Red Square", "starts_at": "2026-12-05T18:00:00-05:00",
            "link": "https://example.org/rsvp", "idempotency_key": str(uuid4()), **changes}


def test_student_publishes_and_owner_or_admin_can_remove(client):
    with TestClient(app) as student, TestClient(app) as reader:
        assert student.post('/api/register', json={"username": "Inviter", "password": "123456"}).status_code == 201
        assert reader.post('/api/register', json={"username": "Reader", "password": "123456"}).status_code == 201
        body = invitation()
        result = student.post('/api/invitations', json=body)
        assert result.status_code == 201
        post = result.json()
        assert post['username'] == 'Inviter'
        assert student.post('/api/invitations', json=body).json()['id'] == post['id']
        assert student.post('/api/invitations', json={**body, 'title': 'Different invitation'}).status_code == 409
        assert reader.get('/api/invitations').json()['items'][0]['id'] == post['id']
        assert reader.delete('/api/invitations/' + post['id']).status_code == 403
        assert student.delete('/api/invitations/' + post['id']).status_code == 204
        post = student.post('/api/invitations', json=invitation()).json()
        assert client.delete('/api/invitations/' + post['id']).status_code == 204
        assert client.get('/api/invitations').json()['total'] == 0


def test_invitation_validation_and_authentication(client):
    with TestClient(app) as visitor:
        assert visitor.get('/api/invitations').status_code == 401
        assert visitor.post('/api/invitations', json=invitation()).status_code == 401
    for change in ({'title': '   '}, {'category': 'Invalid'}, {'starts_at': '2026-12-05T18:00:00'}, {'link': 'javascript:alert(1)'}):
        assert client.post('/api/invitations', json=invitation(**change)).status_code == 422
    assert client.post('/api/invitations', json=invitation(link=None)).status_code == 201
    assert client.get('/api/invitations?page_size=1').json()['total'] == 1


def test_upcoming_events_exclude_started_invitations(client):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    past = client.post('/api/invitations', json=invitation(starts_at=(now - timedelta(days=1)).isoformat())).json()
    upcoming = []
    for index in range(4):
        post = client.post('/api/invitations', json=invitation(title=f'Upcoming {index}', starts_at=(now + timedelta(days=2)).isoformat())).json()
        upcoming.append(post['id'])
    first = client.get('/api/invitations?upcoming=true&page_size=3').json()
    assert first['total'] == 4
    assert [item['id'] for item in first['items']] == list(reversed(upcoming))[:3]
    second = client.get('/api/invitations?upcoming=true&page_size=3&page=2').json()
    assert [item['id'] for item in second['items']] == [upcoming[0]]
    assert past['id'] not in [item['id'] for item in first['items'] + second['items']]
    assert client.get('/api/invitations').json()['total'] == 5
