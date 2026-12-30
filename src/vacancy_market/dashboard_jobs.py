"""Последовательный запуск двух фиксированных команд из локального интерфейса."""
import os
import shutil
import subprocess
import sys
import threading

from .common import ROOT


def command(action):
    if action not in ("init", "online"):
        raise ValueError("Неизвестная операция")
    if action == "init":
        return [sys.executable, "-u", "scripts/update_market.py", "--init"]
    uv = shutil.which("uv")
    if not uv:
        raise OSError("uv не найден. Запустите сервер из терминала с установленным uv.")
    return [uv, "run", "--with", "playwright", "python", "-u", "scripts/update_market.py", "--online"]


class UpdateJob:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle", "message": "", "id": 0}

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, action):
        with self.lock:
            if self.state["status"] == "running":
                return False
            args = command(action)
            self.state = dict(status="running", message="Подготовка обновления…", id=self.state["id"] + 1)
            threading.Thread(target=self._run, args=(args,), daemon=True).start()
            return True

    def _run(self, args):
        try:
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            with subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace") as process:
                last = ""
                for line in process.stdout:
                    print(line.rstrip(), flush=True)
                    if line.strip():
                        last = line.strip()[:200]
                        with self.lock:
                            self.state["message"] = last
                code = process.wait()
            status = "error" if code else "done"
            if code:
                message = last if last.startswith("Обновление остановлено.") else "Подробности ошибки в терминале."
            else:
                message = "Изменений нет." if last.startswith("Нет изменений") else "Рабочая база готова."
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(exc, file=sys.stderr)
            status, message = "error", "Не удалось запустить обновление. Проверьте терминал."
        with self.lock:
            self.state.update(status=status, message=message)
