# -*- coding: utf-8 -*-
"""智能过滤清单回归（v1.4.51）。

背景：下载弹窗「智能过滤（推荐）」走 DEFAULT_SYNC_IGNORE / DEFAULT_SYNC_IGNORE_EXT；
「全部文件」走 sync_all=True，**不走任何过滤**（用户要全量镜像时别建议改这里）。

覆盖：
  1. 新增的构建/测试缓存目录（.next / target / .pytest_cache / .mypy_cache / .ruff_cache /
     .tox / coverage 等）在清单里；dist/build/out 故意不进清单（太通用，防误伤源码）
  2. _should_ignore：忽略目录 / 忽略扩展名；不误伤普通源码、名字只是含关键词的目录
  3. _sftp_stat_tree（假 SFTP）：智能过滤跳过忽略目录与 .log/.exe；sync_all=True 全都返回
  4. _parse_find_record / _remote_stat_tree_fast（假 client）：智能过滤 find 带 -prune，
     sync_all 不带 -prune；解析结果同步遵守过滤
  5. _local_stat_tree：本地目录同样「智能过滤跳过 / 全量不跳过」

用法：python tools/test_sync_ignore.py
"""
import io
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


class FakeEntry:
    def __init__(self, filename, is_dir, size=0, mtime=1700000000):
        self.filename = filename
        self.st_mode = (stat.S_IFDIR | 0o755) if is_dir else (stat.S_IFREG | 0o644)
        self.st_size = size
        self.st_mtime = mtime


class FakeSFTP:
    def __init__(self, tree):
        self.tree = tree

    def listdir_attr(self, path):
        return [FakeEntry(*row) for row in self.tree.get(path, [])]


class FakeStdout:
    class _Ch:
        def close(self):
            pass

    def __init__(self, data):
        self.data = data
        self.pos = 0
        self.channel = FakeStdout._Ch()

    def read(self, n=65536):
        if self.pos >= len(self.data):
            return b""
        chunk = self.data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk


class FakeClient:
    def __init__(self, data):
        self.data = data
        self.cmds = []

    def exec_command(self, cmd, timeout=None):
        self.cmds.append(cmd)
        return None, FakeStdout(self.data), None


def main():
    from backend import sync as S

    ign = S.DEFAULT_SYNC_IGNORE
    need = {".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular",
            "target", ".gradle", "coverage", ".nyc_output",
            ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".hypothesis", ".eggs",
            ".cache", "__MACOSX"}
    missing = sorted(need - ign)
    check("新增构建/缓存目录都在清单里", not missing, str(missing))
    check("原有项保留（.git / node_modules / venv / .vscode）",
          {".git", "node_modules", "venv", ".vscode"} <= ign)
    check("dist / build / out 不列入（防误伤源码）", not ({"dist", "build", "out"} & ign),
          str(sorted({"dist", "build", "out"} & ign)))

    # ---------- _should_ignore ----------
    ign_true = [
        ".git/HEAD", "backend/__pycache__/x.pyc", "proj/node_modules/a/b.js",
        "proj/.venv/bin/python", "web/.next/server/page.js", "rust/target/debug/app",
        "java/target/classes/A.class", "py/.pytest_cache/v/cache/nodeids",
        "py/.mypy_cache/3.12/x.json", "py/.ruff_cache/0/x", "py/.tox/py311/bin/python",
        "web/coverage/lcov.info", "web/.nyc_output/out.json", "x/.cache/foo",
        "proj/.gradle/8.0/x", "pkg/.nuxt/x.js", "pkg/.svelte-kit/x", "pkg/.turbo/x",
        "pkg/.parcel-cache/x", "x.log", "build/tool.exe", "a/b/archive.zip",
    ]
    for rel in ign_true:
        check("忽略 %s" % rel, S._should_ignore(rel))
    ign_false = [
        "src/app.js", "README.md", "docs/next-steps.md", "src/targets/x.ts",
        "web/.nextjs-not-a-dir.md", "notes/.env.example", "app/main.py",
        "coverage-report.md", "target.md", "src/cache/x.py",
    ]
    for rel in ign_false:
        check("不忽略 %s" % rel, not S._should_ignore(rel))

    # ---------- _sftp_stat_tree ----------
    sftp = FakeSFTP({
        "/srv/p": [
            ("src", True), ("node_modules", True), (".next", True),
            ("target", True), (".git", True), ("README.md", False),
            ("run.log", False), ("old", False),
        ],
        "/srv/p/src": [("app.js", False), ("main.py", False), ("x.log", False)],
        "/srv/p/node_modules": [("pkg.js", False)],
        "/srv/p/.next": [("cache.js", False)],
        "/srv/p/target": [("bin", False)],
        "/srv/p/.git": [("HEAD", False)],
    })
    smart = S._sftp_stat_tree(sftp, "/srv/p", "/srv/p", sync_all=False)
    smart_rel = sorted(k[len("/srv/p/"):] for k in smart)
    check("智能过滤只留源码与普通文件", smart_rel == ["README.md", "old", "src/app.js", "src/main.py"], str(smart_rel))
    full = S._sftp_stat_tree(sftp, "/srv/p", "/srv/p", sync_all=True)
    check("全量不过滤（含 node_modules / .next / target / .git / .log / old）",
          len(full) == 10 and any("node_modules/pkg.js" in k for k in full)
          and any(".next/cache.js" in k for k in full) and any(k.endswith("run.log") for k in full),
          str(len(full)))

    # ---------- _parse_find_record ----------
    rec = b"1700000000\t12\t./src/app.js"
    out = {}
    S._parse_find_record(out, "/srv/p", rec, sync_all=False)
    check("find 记录：普通源码保留", "/srv/p/src/app.js" in out)
    out = {}
    S._parse_find_record(out, "/srv/p", b"1700000000\t12\t./.next/cache.js", sync_all=False)
    check("find 记录：智能过滤跳过 .next", out == {}, str(out))
    out = {}
    S._parse_find_record(out, "/srv/p", b"1700000000\t12\t./.next/cache.js", sync_all=True)
    check("find 记录：sync_all 保留 .next", "/srv/p/.next/cache.js" in out)
    out = {}
    S._parse_find_record(out, "/srv/p", b"1700000000\t12\t./run.log", sync_all=False)
    check("find 记录：智能过滤跳过 .log", out == {})

    # ---------- _remote_stat_tree_fast ----------
    data = (b"1700000000\t12\t./src/app.js\0"
            b"1700000000\t34\t./.next/cache.js\0"
            b"1700000000\t56\t./target/bin\0"
            b"1700000000\t78\t./run.log\0"
            b"1700000000\t90\t./README.md\0")
    c1 = FakeClient(data)
    r1 = S._remote_stat_tree_fast(c1, "/srv/p/", sync_all=False) or {}
    rel1 = sorted(k[len("/srv/p/"):] for k in r1)
    check("快速扫描（智能过滤）结果只留源码/文档", rel1 == ["README.md", "src/app.js"], str(rel1))
    check("快速扫描（智能过滤）find 命令带 -prune", "-prune" in c1.cmds[0] and ".next" in c1.cmds[0] and "target" in c1.cmds[0])
    c2 = FakeClient(data)
    r2 = S._remote_stat_tree_fast(c2, "/srv/p/", sync_all=True) or {}
    check("快速扫描（全量）不过滤", len(r2) == 5 and not any("-prune" in c for c in c2.cmds), str(len(r2)))
    check("全量 find 命令不带 -prune", "-prune" not in c2.cmds[0])

    # 取消：命中 cancel_event 时不返回结果
    class Cancel:
        def is_set(self):
            return True

    c3 = FakeClient(data)
    check("取消信号命中返回 None", S._remote_stat_tree_fast(c3, "/srv/p/", sync_all=False, cancel_event=Cancel()) is None)

    # ---------- _local_stat_tree ----------
    tdir = tempfile.mkdtemp(prefix="_dc_sync_ignore_")
    try:
        files = ["src/app.js", "README.md", "run.log", "old.bin",
                 "node_modules/pkg/a.js", ".next/cache.js", "target/bin", ".pytest_cache/x.json"]
        for rel in files:
            fp = os.path.join(tdir, rel)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with io.open(fp, "w", encoding="utf-8") as fh:
                fh.write("x")
        smart_l = sorted(S._local_stat_tree(tdir, sync_all=False).keys())
        check("本地扫描（智能过滤）只留源码/文档", smart_l == ["README.md", "old.bin", "src/app.js"], str(smart_l))
        full_l = sorted(S._local_stat_tree(tdir, sync_all=True).keys())
        check("本地扫描（全量）不过滤", len(full_l) == len(files), str(full_l))
    finally:
        import shutil
        shutil.rmtree(tdir, ignore_errors=True)

    ok_n = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok_n} 项，失败 {len(results) - ok_n} 项")
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
