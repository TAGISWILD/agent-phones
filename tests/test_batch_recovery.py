import json
import sys

import pytest
from httpx import ASGITransport, AsyncClient

from agentic_os import actions as a
from agentic_os import bridge, cli
from agentic_os import phones as p
from agentic_os.server import build


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ROOT", tmp_path)
    monkeypatch.setattr(p, "AVDS", tmp_path / "avd")
    p.initialize()
    base = p.folder("demo")
    base.mkdir(parents=True)
    p.save(
        base / "phone.json",
        {"name": "demo", "avd": "demo", "agent": "Bot", "port": None, "pid": None},
    )
    monkeypatch.setattr(p, "ready", p.read)
    return "demo"


async def failure(client, phone, steps, monkeypatch, capsys, tmp_path):
    if client == "cli":
        path = tmp_path / "steps.json"
        path.write_text(json.dumps(steps))
        monkeypatch.setattr(sys, "argv", ["aos", "batch", phone, str(path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        return json.loads(capsys.readouterr().err)
    if client == "rest":
        async with AsyncClient(
            transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
        ) as http:
            response = await http.post(
                f"/api/phones/{phone}/batch",
                json=steps,
                headers={"Authorization": "Bearer " + p.api_token()},
            )
            assert response.status_code == 409
            return response.json()
    result = await bridge.server.call_tool(
        "run_batch", {"phone": phone, "steps": steps}
    )
    assert result.isError
    return result.structuredContent


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["cli", "rest", "mcp"])
@pytest.mark.parametrize("takeover", [False, True])
async def test_batch_recovery(client, takeover, phone, monkeypatch, capsys, tmp_path):
    sent = []

    def send(_, *args):
        sent.append(args)
        if takeover:
            (p.folder(phone) / "owner").touch()

    monkeypatch.setattr(a, "send_input", send)
    monkeypatch.setattr(a, "snapshot", lambda *_: {"package": "demo", "nodes": []})
    steps = [
        {"op": "key", "key": "home"},
        {"op": "click", "label": "missing", "timeout": 0},
        {"op": "key", "key": "back"},
    ]
    data = await failure(client, phone, steps, monkeypatch, capsys, tmp_path)
    assert data["completed_steps"] == 1
    assert data["failed_step"] == 2
    assert data["failed_op"] == "click"
    assert "inspect" in data["recovery"].lower()
    if takeover:
        assert "Owner has control" in data["error"]
    assert sent == [("keyevent", "KEYCODE_HOME")]
