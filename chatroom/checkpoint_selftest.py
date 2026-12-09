"""验证 checkpoints：git 隐藏引用快照、diff、回滚。"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import checkpoints

TID = "t-checkpoint-test"


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def main():
    with tempfile.TemporaryDirectory() as d:
        sh(d, "git", "init", "-q")
        sh(d, "git", "config", "user.email", "test@example.com")
        sh(d, "git", "config", "user.name", "Test")
        with open(os.path.join(d, "base.txt"), "w") as f:
            f.write("hello\n")
        sh(d, "git", "add", ".")
        sh(d, "git", "commit", "-qm", "base")

        assert checkpoints.available(d)
        print("[1/6] git 仓库识别 OK")

        # turn 开始前有未提交改动 + 未跟踪文件，也要完整收进快照
        with open(os.path.join(d, "base.txt"), "a") as f:
            f.write("old line\n")
        with open(os.path.join(d, "untracked.txt"), "w") as f:
            f.write("keep me\n")
        before = checkpoints.snapshot(d, TID, "before")
        assert before, "before 快照失败"
        print("[2/6] before 快照（含未跟踪）OK")

        # agent 干活：改老文件 + 加新文件
        with open(os.path.join(d, "base.txt"), "w") as f:
            f.write("hello\nagent line\n")
        with open(os.path.join(d, "new.txt"), "w") as f:
            f.write("generated\n")
        after = checkpoints.snapshot(d, TID, "after")
        assert after and after != before
        print("[3/6] after 快照 OK")

        dtext = checkpoints.diff(d, TID, "after")
        assert "agent line" in dtext and "old line" in dtext, dtext
        files = checkpoints.changed_files(d, TID, "after")
        paths = {x["path"] for x in files}
        assert "base.txt" in paths and "new.txt" in paths, paths
        print(f"[4/6] diff + 文件清单 OK：{sorted(paths)}")

        ok, msg = checkpoints.rollback(d, TID)
        assert ok, msg
        assert open(os.path.join(d, "base.txt")).read() == "hello\nold line\n"
        assert os.path.isfile(os.path.join(d, "untracked.txt")), "原有的未跟踪文件不该被删"
        assert not os.path.exists(os.path.join(d, "new.txt")), "turn 新增的文件该被删掉"
        print("[5/6] 回滚 OK（恢复改动、删新增、保留原有未跟踪）")

        checkpoints.drop(d, TID)
        assert not checkpoints.has(d, TID, "before")
        assert not checkpoints.has(d, TID, "after")
        print("[6/6] 隐藏引用清理 OK")

    print("checkpoints selftest: ALL PASS")


if __name__ == "__main__":
    main()
