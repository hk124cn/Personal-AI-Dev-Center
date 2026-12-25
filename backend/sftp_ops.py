# -*- coding: utf-8 -*-
"""Web SFTP 文件管理（v1.4.48）的路径护栏与远端遍历工具。

安全边界（面板能连 SSH 的机器上，SFTP 只允许在「家目录 + 项目配置的 remote_path」内活动）：
  - 所有请求路径先按家目录展开 `~`、相对路径，再做 POSIX 归一；
  - 可能时用 SFTP realpath（sftp.normalize）解析软链，解析后仍必须落在允许根目录内；
  - 删除 / 重命名永远不能以根目录本身为目标；
  - 上传先写临时文件（.dc-upload-<rand>）再原子改名，避免半截文件；列表隐藏临时文件。

本模块只做纯逻辑 / 与 paramiko SFTP 同接口的调用，方便用假 SFTP 单测。
"""
import posixpath
import stat as _stat

TEMP_PREFIX = ".dc-upload-"


class SftpPathError(Exception):
    """路径越界 / 非法等业务错误（status 会映射成 HTTP 状态码）。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def norm_path(p) -> str:
    """POSIX 归一：确保绝对路径、去掉 ..，拒绝控制字符。"""
    if p is None:
        return "/"
    if not isinstance(p, str):
        raise SftpPathError("路径格式不正确", 400)
    if "\x00" in p or "\n" in p or "\r" in p:
        raise SftpPathError("路径含非法字符", 400)
    s = p.strip()
    if not s:
        return "/"
    if not s.startswith("/"):
        s = "/" + s
    return posixpath.normpath(s)


def expand_home(p: str, home: str) -> str:
    """把 ~ / ~/xxx / 相对路径按家目录展开并归一。"""
    s = (p or "").strip()
    if s in ("", "~"):
        return norm_path(home)
    if s.startswith("~/"):
        return norm_path(home.rstrip("/") + "/" + s[2:])
    if not s.startswith("/"):
        return norm_path(home.rstrip("/") + "/" + s)
    return norm_path(s)


def join_path(parent: str, name: str) -> str:
    parent = norm_path(parent)
    if parent == "/":
        return "/" + name
    return parent.rstrip("/") + "/" + name


def parent_of(path: str):
    p = norm_path(path)
    if p == "/":
        return None
    return posixpath.dirname(p) or "/"


def basename_of(path: str) -> str:
    return posixpath.basename(norm_path(path)) or "download"


def is_within(path: str, root: str) -> bool:
    p = norm_path(path)
    r = norm_path(root)
    if r == "/":
        return p.startswith("/")
    return p == r or p.startswith(r + "/")


def in_roots(path: str, roots) -> bool:
    return any(is_within(path, r) for r in (roots or []))


def _realpath(sftp, path, allow_missing=False):
    try:
        real = sftp.normalize(path)
        return norm_path(real) if real else None
    except Exception:
        if not allow_missing:
            return None
    # 目标不存在（新建 / 上传 / 重命名目标）：解析父目录的真实路径再拼回文件名
    parent = parent_of(path)
    if parent is None:
        return "/"
    try:
        rp = sftp.normalize(parent)
    except Exception:
        return None
    if not rp:
        return None
    return join_path(rp, posixpath.basename(norm_path(path)))


def resolve_safe(sftp, roots, raw_path, home, allow_missing=False, allow_root=True):
    """把请求路径解析为真实路径，并校验仍落在 roots 内。"""
    expanded = expand_home(raw_path, home)
    if not in_roots(expanded, roots):
        raise SftpPathError("路径不在允许访问的目录内", 403)
    real = _realpath(sftp, expanded, allow_missing=allow_missing)
    if real is None:
        raise SftpPathError("路径不存在", 404)
    if not in_roots(real, roots):
        raise SftpPathError("路径（经软链解析后）不在允许访问的目录内", 403)
    if not allow_root and any(norm_path(r) == real for r in roots):
        raise SftpPathError("不允许修改根目录本身", 400)
    return real


def _is_dir_mode(mode) -> bool:
    return _stat.S_ISDIR(int(mode or 0))


def _is_link_mode(mode) -> bool:
    return _stat.S_ISLNK(int(mode or 0))


def list_dir(sftp, path):
    """列目录（不进入软链目录；隐藏上传临时文件），目录在前、按名排序。"""
    entries = []
    for attr in sftp.listdir_attr(path):
        name = getattr(attr, "filename", "")
        if not name or name in (".", "..") or name.startswith(TEMP_PREFIX):
            continue
        mode = getattr(attr, "st_mode", 0) or 0
        entries.append({
            "name": name,
            "path": join_path(path, name),
            "is_dir": _is_dir_mode(mode),
            "is_link": _is_link_mode(mode),
            "size": int(getattr(attr, "st_size", 0) or 0),
            "mtime": int(getattr(attr, "st_mtime", 0) or 0),
        })
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    return entries


def safe_filename(name: str) -> str:
    """上传文件名只接受纯文件名（不接受路径分隔符 / .. / 临时前缀）。"""
    n = (name or "").strip()
    if (not n or n in (".", "..") or "/" in n or "\\" in n
            or "\x00" in n or "\n" in n or n.startswith(TEMP_PREFIX)):
        raise SftpPathError("文件名不合法", 400)
    return n


def _rm_tree(sftp, path, counter, max_entries):
    for attr in sftp.listdir_attr(path):
        name = getattr(attr, "filename", "")
        if name in (".", ".."):
            continue
        p = join_path(path, name)
        mode = getattr(attr, "st_mode", 0) or 0
        if _is_dir_mode(mode) and not _is_link_mode(mode):
            _rm_tree(sftp, p, counter, max_entries)
        else:
            sftp.remove(p)
            counter[0] += 1
            if counter[0] > max_entries:
                raise SftpPathError("目录条目过多，已中止（可改用 SSH 清理）", 400)
    sftp.rmdir(path)
    counter[0] += 1
    if counter[0] > max_entries:
        raise SftpPathError("目录条目过多，已中止（可改用 SSH 清理）", 400)


def delete_target(sftp, path, recursive=False, max_entries=3000):
    """删除文件 / 目录；递归删除目录必须显式 recursive=True。返回删除条目数。"""
    st = sftp.lstat(path)
    mode = getattr(st, "st_mode", 0) or 0
    if _is_dir_mode(mode):
        if not recursive:
            sftp.rmdir(path)  # 非空目录由远端报错，交给调用方提示
            return 1
        counter = [0]
        _rm_tree(sftp, path, counter, max_entries)
        return counter[0]
    sftp.remove(path)
    return 1
