import ctypes
import sys
import tempfile
import time
import unittest
from ctypes import wintypes
from pathlib import Path

from ag_codex_bridge.winjob import ManagedProcess

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def _is_alive(pid: int) -> bool:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(h)


class WinJobTests(unittest.TestCase):
    def test_managed_process_kills_grandchild_and_handles_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            in_f = root / "in.txt"
            out_f = root / "out.txt"
            err_f = root / "err.txt"
            in_f.write_text("中文测试输入：你好世界\n", encoding="utf-8")

            code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().upper())"
            proc = ManagedProcess([sys.executable, "-c", code], root, in_f, out_f, err_f)
            proc.start()
            rc = proc.wait(timeout_seconds=10.0)
            self.assertEqual(rc, 0)
            self.assertIn("中文测试输入", out_f.read_text(encoding="utf-8"))

            # Now test process tree termination + file lock release
            pid_f = root / "gc.pid"
            lock_f = root / "lock.txt"
            in2 = root / "in2.txt"
            out2 = root / "out2.txt"
            err2 = root / "err2.txt"
            in2.write_text("", encoding="utf-8")

            gc_code = (
                "import os, time\n"
                f"open(r'{pid_f}', 'w').write(str(os.getpid()))\n"
                f"f = open(r'{lock_f}', 'a', buffering=1)\n"
                "for i in range(600):\n"
                "    f.write(f'{i}\\n')\n"
                "    time.sleep(0.1)\n"
            )
            parent_code = (
                "import subprocess, sys\n"
                f"p = subprocess.Popen([sys.executable, '-c', {gc_code!r}])\n"
                "p.wait()\n"
            )
            proc2 = ManagedProcess([sys.executable, "-c", parent_code], root, in2, out2, err2)
            parent_pid = proc2.start()

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if pid_f.exists() and lock_f.exists() and lock_f.stat().st_size > 0:
                    break
                time.sleep(0.05)

            self.assertTrue(pid_f.exists())
            gc_pid = int(pid_f.read_text().strip())
            self.assertTrue(_is_alive(parent_pid))
            self.assertTrue(_is_alive(gc_pid))

            exited = proc2.terminate_tree(settle_seconds=3.0)
            self.assertTrue(exited)
            time.sleep(0.2)
            self.assertFalse(_is_alive(parent_pid))
            self.assertFalse(_is_alive(gc_pid))
            lock_f.unlink()


if __name__ == "__main__":
    unittest.main()
