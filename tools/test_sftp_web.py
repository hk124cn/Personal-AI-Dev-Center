# -*- coding: utf-8 -*-
"""Web SFTP 文件管理回归（v1.4.48）。

用内存假 SFTP（不碰真实服务器）验证：
  1. 路径护栏：家目录 + 项目 remote_path 根目录，越界 / 软链逃逸 / 根目录修改全部拒绝
  2. 列目录（隐藏上传临时文件）、文本预览（二进制 / 截断）、流式下载
  3. 上传（原始字节流 → 临时文件 → 原子改名）、同名覆盖、非法文件名
  4. 新建目录 / 重命名 / 删除（非空目录需递归确认；根目录不可删）
  5. 接口挂在 /api/ 下，remote_access 开启时同样受访问令牌保护
  6. 前端：服务器详情入口 / SFTP 弹窗函数

用法：python tools/test_sftp_web.py
"""
import io
import json
import os
import posixpath
import stat as statmod
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), name + ((" -> " + str(extra)) if extra else "")))


class FakeAttr:
    def __init__(self, filename, mode, size=0, mtime=1700000000):
        self.filename = filename
        self.st_mode = mode
        self.st_size = size
        self.st_mtime = mtime


class FakeFile:
    def __init__(self, sftp, path, mode):
        self.sftp = sftp
        self.path = path
        self.mode = mode
        self.buf = bytearray()
        self.pos = 0
        self.closed = False
        if "r" in mode:
            key = sftp._resolve(path)
            if key not in sftp.files:
                raise FileNotFoundError(path)
            self.data = sftp.files[key]
        else:
            self.data = b""

    def read(self, n=-1):
        if n is None or n < 0:
            n = len(self.data) - self.pos
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out

    def write(self, b):
        if self.closed:
            raise ValueError("closed")
        self.buf.extend(b)
        return len(b)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if "w" in self.mode:
            self.sftp.files[self.path] = bytes(self.buf)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeSFTP:
    def __init__(self, home="/home/tester"):
        self.home = home
        self.dirs = {"/", "/home", home, home + "/notes", "/opt", "/opt/app", "/opt/app/src", "/etc"}
        self.files = {
            home + "/a.txt": b"hello world\n",
            home + "/notes/todo.md": b"# todo\n",
            home + "/.dc-upload-hidden": b"tmp",
            "/opt/app/main.py": b"print(1)\n",
            "/etc/passwd": b"root:x:0:0\n",
        }
        self.links = {home + "/escape": "/etc/passwd", home + "/esc_dir": "/etc"}
        self.closed = False

    def close(self):
        self.closed = True

    def _p(self, path):
        p = path or "."
        if p == "." or p == "":
            return self.home
        if not p.startswith("/"):
            p = self.home.rstrip("/") + "/" + p
        return posixpath.normpath(p)

    def _resolve(self, path):
        p = self._p(path)
        hops = 0
        while p in self.links and hops < 5:
            p = self.links[p]
            hops += 1
        return p

    def normalize(self, path):
        p = self._resolve(path)
        if p in self.dirs or p in self.files:
            return p
        raise FileNotFoundError(path)

    def _attr(self, name, full):
        if full in self.links:
            return FakeAttr(name, statmod.S_IFLNK | 0o777, len(self.links[full]))
        if full in self.dirs:
            return FakeAttr(name, statmod.S_IFDIR | 0o755, 4096)
        return FakeAttr(name, statmod.S_IFREG | 0o644, len(self.files.get(full, b"")))

    def listdir_attr(self, path):
        p = self._resolve(path)
        if p not in self.dirs:
            raise OSError("not a directory: " + p)
        prefix = "/" if p == "/" else p.rstrip("/") + "/"
        names = set()
        for coll in (self.dirs, self.files, self.links):
            for item in coll:
                if item == p or not item.startswith(prefix):
                    continue
                rest = item[len(prefix):]
                if rest and "/" not in rest:
                    names.add(rest)
        return [self._attr(n, prefix + n) for n in sorted(names)]

    def stat(self, path):
        p = self._resolve(path)
        if p in self.dirs or p in self.files:
            return self._attr(p.rsplit("/", 1)[-1], p)
        raise FileNotFoundError(path)

    def lstat(self, path):
        p = self._p(path)
        if p in self.links:
            return FakeAttr(p.rsplit("/", 1)[-1], statmod.S_IFLNK | 0o777, len(self.links[p]))
        return self.stat(p)

    def open(self, path, mode="rb"):
        if "r" in mode:
            return FakeFile(self, path, mode)
        p = self._p(path)
        parent = posixpath.dirname(p) or "/"
        if parent not in self.dirs:
            raise FileNotFoundError(path)
        if p in self.dirs:
            raise IsADirectoryError(path)
        return FakeFile(self, p, mode)

    def mkdir(self, path):
        p = self._p(path)
        parent = posixpath.dirname(p) or "/"
        if parent not in self.dirs:
            raise FileNotFoundError(path)
        if p in self.dirs or p in self.files:
            raise OSError(17, "File exists")
        self.dirs.add(p)

    def rmdir(self, path):
        p = self._p(path)
        if p not in self.dirs:
            raise FileNotFoundError(path)
        prefix = p.rstrip("/") + "/"
        for coll in (self.dirs, self.files, self.links):
            if any(item.startswith(prefix) for item in coll):
                raise OSError(39, "Directory not empty")
        self.dirs.discard(p)

    def remove(self, path):
        p = self._p(path)
        if p in self.links:
            self.links.pop(p)
            return
        if p not in self.files:
            raise FileNotFoundError(path)
        self.files.pop(p)

    def _move(self, src, dst):
        src = self._p(src)
        dst = self._p(dst)
        if src == dst:
            return
        parent = posixpath.dirname(dst) or "/"
        if parent not in self.dirs:
            raise FileNotFoundError(dst)
        if src in self.dirs:
            if dst in self.dirs or dst in self.files:
                raise OSError(17, "File exists")
            prefix = src.rstrip("/") + "/"
            for coll in (self.dirs, self.files, self.links):
                for item in list(coll):
                    if item == src or item.startswith(prefix):
                        coll.remove(item)
                        coll.add(dst + item[len(src):])
        elif src in self.files:
            self.files[dst] = self.files.pop(src)
        elif src in self.links:
            self.links[dst] = self.links.pop(src)
        else:
            raise FileNotFoundError(src)

    def rename(self, src, dst):
        if self._p(dst) in self.dirs or self._p(dst) in self.files or self._p(dst) in self.links:
            raise OSError(17, "File exists")
        self._move(src, dst)

    def posix_rename(self, src, dst):
        d = self._p(dst)
        if d in self.files:
            self.files.pop(d)
        elif d in self.links:
            self.links.pop(d)
        elif d in self.dirs:
            raise OSError(17, "Is a directory")
        self._move(src, dst)


class FakeClient:
    def __init__(self, sftp):
        self.sftp = sftp

    def open_sftp(self):
        return self.sftp


def main():
    from backend import app as A
    from fastapi.testclient import TestClient

    tdir = tempfile.mkdtemp(prefix="_dc_sftp_")
    cfg_path = Path(tdir) / "config.json"
    cfg = {
        "servers": [
            {"id": "s1", "name": "测试机", "host": "127.0.0.1", "port": 22, "user": "tester",
             "key_path": "k", "sftp_roots": ["~/extra"]},
            {"id": "nokey", "name": "无密钥", "host": "127.0.0.1", "port": 22, "user": "tester"},
        ],
        "projects": [{"id": "p1", "name": "P1", "server": "s1", "remote_path": "/opt/app"}],
    }
    with io.open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    orig_cfg = A.CONFIG_PATH
    orig_get = A._get_pooled_client
    orig_drop = A._monitor_pool_drop
    sftp = FakeSFTP()
    client = FakeClient(sftp)
    A.CONFIG_PATH = cfg_path
    A._get_pooled_client = lambda server: client
    A._monitor_pool_drop = lambda *a, **k: None
    tc = TestClient(A.app)

    try:
        # ---------- 1) 浏览 ----------
        r = tc.get("/api/sftp/s1/list")
        check("列家目录 200", r.status_code == 200, str(r.status_code))
        j = r.json()
        check("默认打开家目录", j.get("path") == "/home/tester", str(j.get("path")))
        roots = j.get("roots", [])
        check("允许根目录=家目录+项目 remote_path", "/home/tester" in roots and "/opt/app" in roots, str(roots))
        names = [e["name"] for e in j.get("entries", [])]
        check("目录排前且含子目录", j["entries"][0]["name"] == "notes" and j["entries"][0]["is_dir"], str(names))
        check("隐藏上传临时文件", ".dc-upload-hidden" not in names, str(names))
        check("根目录没有上一级", j.get("parent") is None, str(j.get("parent")))

        r = tc.get("/api/sftp/s1/list", params={"path": "/opt/app"})
        ent = r.json().get("entries", [])
        check("列项目 remote_path", r.status_code == 200 and any(e["name"] == "main.py" for e in ent), str(ent))
        check("项目目录上一级被限制在根内", r.json().get("parent") is None, str(r.json().get("parent")))

        # 路径越界 / 软链逃逸
        for p in ("/etc", "/home/tester/../../etc", "/opt/app/../..", "/root"):
            rr = tc.get("/api/sftp/s1/list", params={"path": p})
            check("越界路径拒绝 " + p, rr.status_code == 403, str(rr.status_code))
        rr = tc.get("/api/sftp/s1/list", params={"path": "/home/tester/escape"})
        check("软链逃逸目录拒绝", rr.status_code == 403, str(rr.status_code))
        rr = tc.get("/api/sftp/s1/list", params={"path": "/home/tester/nope"})
        check("根内不存在路径 404", rr.status_code == 404, str(rr.status_code))
        rr = tc.get("/api/sftp/s1/list", params={"path": "/no/such/dir"})
        check("根外不存在路径 403", rr.status_code == 403, str(rr.status_code))

        # ---------- 2) 预览 / 下载 ----------
        r = tc.get("/api/sftp/s1/read", params={"path": "/home/tester/a.txt"})
        check("文本预览内容正确", r.status_code == 200 and r.json().get("text") == "hello world\n"
              and not r.json().get("binary"), str(r.json()))
        r = tc.get("/api/sftp/s1/read", params={"path": "a.txt"})
        check("相对路径按家目录解析", r.status_code == 200 and r.json().get("text") == "hello world\n")
        sftp.files["/home/tester/bin.dat"] = b"\x00\x01\x02"
        r = tc.get("/api/sftp/s1/read", params={"path": "/home/tester/bin.dat"})
        check("二进制文件标记 binary", r.status_code == 200 and r.json().get("binary") is True
              and r.json().get("text") == "", str(r.json()))
        sftp.files["/home/tester/big.txt"] = b"x" * 5000
        r = tc.get("/api/sftp/s1/read", params={"path": "/home/tester/big.txt", "max_bytes": 1024})
        check("预览按 max 截断", r.status_code == 200 and r.json().get("truncated") is True
              and len(r.json().get("text", "")) == 1024, str(len(r.json().get("text", ""))))
        rr = tc.get("/api/sftp/s1/read", params={"path": "/home/tester/escape"})
        check("软链逃逸读取拒绝", rr.status_code == 403, str(rr.status_code))

        r = tc.get("/api/sftp/s1/download", params={"path": "/home/tester/a.txt"})
        check("下载内容正确", r.status_code == 200 and r.content == b"hello world\n", str(r.content[:30]))
        check("下载带 attachment 文件名", "attachment" in r.headers.get("content-disposition", "")
              and "a.txt" in r.headers.get("content-disposition", ""), r.headers.get("content-disposition"))
        check("下载带 Content-Length", r.headers.get("content-length") == "12", r.headers.get("content-length"))
        rr = tc.get("/api/sftp/s1/download", params={"path": "/home/tester/notes"})
        check("目录不能下载", rr.status_code == 400, str(rr.status_code))
        rr = tc.get("/api/sftp/s1/download", params={"path": "/home/tester/escape"})
        check("软链逃逸下载拒绝", rr.status_code == 403, str(rr.status_code))

        # ---------- 3) 上传 ----------
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester/notes", "name": "中文.txt"},
                    content=b"new content")
        check("上传成功", r.status_code == 200 and r.json().get("size") == 11, str(r.json()))
        check("上传写入目标文件", sftp.files.get("/home/tester/notes/中文.txt") == b"new content")
        check("上传后无临时文件残留", not any(k.startswith("/home/tester/notes/.dc-upload-")
                                          for k in sftp.files), str(list(sftp.files.keys())))
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester", "name": "a.txt"}, content=b"overwritten")
        check("同名文件覆盖", r.status_code == 200 and sftp.files["/home/tester/a.txt"] == b"overwritten")
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester", "name": "notes"}, content=b"x")
        check("拒绝覆盖同名目录", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/upload", params={"path": "/etc", "name": "x.txt"}, content=b"x")
        check("上传到越界目录拒绝", r.status_code == 403, str(r.status_code))
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester", "name": "../evil.txt"}, content=b"x")
        check("非法文件名拒绝", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester", "name": ".dc-upload-x"}, content=b"x")
        check("临时前缀文件名拒绝", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/upload", params={"path": "/home/tester", "name": "escape"}, content=b"pwn")
        check("上传覆盖软链（逃逸）拒绝", r.status_code == 403, str(r.status_code))
        check("软链目标未被写入", sftp.files["/etc/passwd"] == b"root:x:0:0\n")

        # ---------- 4) 新建目录 / 重命名 ----------
        r = tc.post("/api/sftp/s1/mkdir", json={"path": "/home/tester/newdir"})
        check("新建目录成功", r.status_code == 200 and "/home/tester/newdir" in sftp.dirs, str(r.json()))
        r = tc.post("/api/sftp/s1/mkdir", json={"path": "/home/tester/newdir"})
        check("同名目录 409", r.status_code == 409, str(r.status_code))
        r = tc.post("/api/sftp/s1/mkdir", json={"path": "/home/tester/escape/x"})
        check("经软链新建目录拒绝", r.status_code == 403, str(r.status_code))
        r = tc.post("/api/sftp/s1/rename", json={"path": "/home/tester/a.txt", "new_path": "/home/tester/b.txt"})
        check("重命名成功", r.status_code == 200 and "/home/tester/b.txt" in sftp.files
              and "/home/tester/a.txt" not in sftp.files, str(r.json()))
        r = tc.post("/api/sftp/s1/rename", json={"path": "/home/tester/b.txt", "new_path": "/opt/app/main.py"})
        check("重命名到已存在目标 409", r.status_code == 409, str(r.status_code))
        r = tc.post("/api/sftp/s1/rename", json={"path": "/home/tester", "new_path": "/home/tester2"})
        check("重命名根目录拒绝", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/rename", json={"path": "/home/tester/b.txt", "new_path": "/etc/b.txt"})
        check("重命名到越界位置拒绝", r.status_code == 403, str(r.status_code))

        # ---------- 5) 删除 ----------
        r = tc.post("/api/sftp/s1/delete", json={"path": "/home/tester/newdir"})
        check("删除空目录成功", r.status_code == 200 and "/home/tester/newdir" not in sftp.dirs)
        r = tc.post("/api/sftp/s1/delete", json={"path": "/home/tester/notes"})
        check("非空目录非递归删除 400", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/delete", json={"path": "/home/tester/notes", "recursive": True})
        check("递归删除目录成功", r.status_code == 200 and r.json().get("deleted", 0) >= 2
              and "/home/tester/notes" not in sftp.dirs, str(r.json()))
        r = tc.post("/api/sftp/s1/delete", json={"path": "/home/tester"})
        check("删除根目录拒绝", r.status_code == 400, str(r.status_code))
        r = tc.post("/api/sftp/s1/delete", json={"path": "/etc/passwd"})
        check("删除越界文件拒绝", r.status_code == 403, str(r.status_code))
        r = tc.post("/api/sftp/s1/delete", json={"path": "/home/tester/b.txt"})
        check("删除文件成功", r.status_code == 200 and "/home/tester/b.txt" not in sftp.files)

        # ---------- 6) 服务器校验 ----------
        r = tc.get("/api/sftp/nokey/list")
        check("未配置密钥的服务器 400", r.status_code == 400, str(r.status_code))
        r = tc.get("/api/sftp/nope/list")
        check("不存在的服务器 404", r.status_code == 404, str(r.status_code))

        # ---------- 7) 远程访问令牌保护 ----------
        cfg2 = dict(cfg)
        cfg2["remote_access"] = {"enabled": True, "token": "tok123"}
        with io.open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg2, fh)
        A._refresh_remote_state(force=True)
        r = tc.get("/api/sftp/s1/list")
        check("开启远程访问后无令牌 401", r.status_code == 401, str(r.status_code))
        r = tc.get("/api/sftp/s1/list", headers={"X-DevCenter-Token": "tok123"})
        check("带令牌可访问 SFTP", r.status_code == 200, str(r.status_code))
        with io.open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        A._refresh_remote_state(force=True)

        # ---------- 8) 纯函数边界 ----------
        from backend import sftp_ops
        check("norm_path 归一 ..", sftp_ops.norm_path("/a/b/../c") == "/a/c")
        check("expand_home 展开 ~", sftp_ops.expand_home("~/x", "/home/u") == "/home/u/x")
        check("expand_home 相对路径", sftp_ops.expand_home("x", "/home/u") == "/home/u/x")
        check("safe_filename 拒绝斜杠", _raises(lambda: sftp_ops.safe_filename("../a")))
        check("is_within 前缀不误判", not sftp_ops.is_within("/home/u2", "/home/u"))
        check("is_within 根内子路径", sftp_ops.is_within("/home/u/x", "/home/u"))

        # ---------- 9) 前端接入 ----------
        html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        for needle in ("function openSftp", "function sftpHTML", "function sftpUploadFiles",
                       "/api/sftp/", "文件管理", "openSftp('${s.id}')", "function sftpDelete"):
            check("前端: " + needle, needle in html)
    finally:
        A.CONFIG_PATH = orig_cfg
        A._get_pooled_client = orig_get
        A._monitor_pool_drop = orig_drop
        A._refresh_remote_state(force=True)

    passed = sum(1 for ok, _ in results if ok)
    for ok, name in results:
        if not ok:
            print("FAIL  " + name)
    print("结果: %d/%d 通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


def _raises(fn):
    try:
        fn()
        return False
    except Exception:
        return True


if __name__ == "__main__":
    sys.exit(main())
