"""Exercise the real Desk timer with a temporary store and a simulated clock."""
from pathlib import Path
from tempfile import TemporaryDirectory

from desk.core import Agenda
from desk.memo import stamp_of
from desk.main import memo_alert_payload


def main():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "notes.json"
        agenda = Agenda(path, 0)
        params = {"seconds": 30, "label": "检查训练结果"}
        print("desk_timer", params)
        result = agenda.invoke("desk_timer", params)
        if "error" in result:
            raise RuntimeError(result["error"])
        print(result["message"])

        # A fresh instance reads the same file without any active voice session.
        reopened = Agenda(path, 0)
        note = reopened.notes[0]
        assert note["kind"] == "timer" and note["text"] == params["label"]
        due_at = stamp_of(note["remind_at"])
        print("从磁盘读取到期时间", note["remind_at"])
        assert not reopened.memo_due(due_at - 1)
        hits = reopened.memo_due(due_at)
        assert len(hits) == 1 and hits[0]["text"] == params["label"]
        print(memo_alert_payload(hits)[0])
        assert not reopened.memo_due(due_at + 1)
        print("已验证：提前一秒未触发，到期触发，下一秒未重复。")


if __name__ == "__main__":
    main()
