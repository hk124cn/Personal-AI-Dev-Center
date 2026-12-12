# -*- coding: utf-8 -*-
"""跑分前暂停常驻 AI 助手（OpenClaw「小龙虾」/ Hermes Agent「爱马仕」），跑完自动恢复。

为什么要有：这两个助手接着 QQ / Telegram 等聊天渠道，常驻内存（几百 MB 到 1 GB 以上）。
小内存机器上被它们占掉一块，Geekbench 6 的可用内存门槛（默认 1.5 GB）就不够了，
预检会把 CPU 跑分整段跳过。跑标准 / 完整档之前先把它们停掉，跑完原样拉起来。
快速体检只占几十 MB，不暂停（暂停只会让助手白白断线）。

只动「能干净地停、也能原样拉起来」的：
  · systemd 服务：系统级、当前 SSH 账号的用户级、（root / 免密 sudo 时）其他账号的用户级
      → systemctl stop / start。它们大多设了 Restart=always，直接杀进程会被立刻拉起，必须 stop。
  · Docker 容器（容器名或镜像名能认出来的）→ docker stop / docker start
只报告、不动的（停了没法原样拉回来，或者会连累别的程序）：
  · 别的方式起的：tmux / screen / nohup / pm2 / supervisor …，不知道原来是怎么起的
  · 带 --rm 的容器（一停就被删掉）、Swarm / Kubernetes 管着的容器（停了会另起一个）
  · systemd-run 起的临时服务（一停就没了）
  · 有别的在跑的服务依赖它（Requires= / BindsTo= / PartOf=）：停它会连带停掉那个，起的时候却不会带起来

怎么认：
  · OpenClaw：单元名 / 容器名 / 镜像名里有 openclaw（以及改名前的 clawdbot / moltbot）
  · Hermes：单元名里有 hermes-gateway / hermes-agent；或者单元名有 hermes、且 ExecStart 里有
    gateway / hermes_cli / hermes-agent（避免误伤同名的别的程序，比如区块链的 hermes 中继）
  · 单元名是自己起的（看不出来）：ExecStart 里同时有 openclaw（或 hermes）和 gateway 也算
  · 进程：命令行里同时有 openclaw（clawdbot / moltbot）和 gateway，或 hermes 和 gateway。
    ⚠️ 命令行只在服务器上匹配，**不传回来**（里面可能带着令牌）；传回来的只有进程号、
    所属 cgroup、占用内存。账号名只在内存里用来拼命令，不进结果、不落盘。

保险（任何一环出事，助手都不会一直停着）：
  1. 先把恢复脚本和「停了哪些」写到服务器上（~/.devcenter_agents_resume.sh、
     ~/.devcenter_agents_paused），再动手停；
  2. 动手前先在服务器上起一个后台保险进程（setsid nohup）：到期限还没被正常恢复，
     就自己执行恢复。期限 = 这一档最长可能跑多久（WATCHDOG_SEC）；
  3. 跑分不管成功、失败还是取消，最后都会恢复；SSH 断了会重连再恢复。
     重连恢复时，服务器上那段暂停脚本可能还没停完：恢复脚本先在记录里写 RESUMING，
     暂停脚本看到就不再往下停，刚停的那个自己拉回来；
  4. 下次跑分开头如果发现上次的暂停记录还在，先恢复再说；恢复不了这次就不暂停（免得把旧记录冲掉）。
起来之后等 3 秒再看一眼状态：刚起来就崩的，会再试一次，还不行就如实报告。
正常恢复后，服务器上的两个文件都会删掉，保险进程也会撤掉。
"""
import base64
import re
import shlex
import uuid

KINDS = ("openclaw", "hermes")
KIND_LABELS = {"openclaw": "OpenClaw", "hermes": "Hermes"}
SCOPE_LABELS = {
    "system": "系统服务",
    "user": "用户服务",
    "user-other": "其他账号的用户服务",
    "docker": "Docker 容器",
}

# 只有这几档会暂停
PAUSE_PROFILES = ("standard", "full")

# 服务器上的保险期限（秒）：这一档最长可能跑多久，再加余量。正常跑完马上就恢复了，用不到它。
#   standard：基础体检 4 分钟 + fio / iperf3 各 15 分钟 + Geekbench 20 分钟 + 下载等 ≈ 1 小时
#   full：再加路由 / IP 质量 / 流媒体检测
WATCHDOG_SEC = {"quick": 15 * 60, "standard": 75 * 60, "full": 120 * 60}

_UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:\-]+\.service$")
_CTR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*\$?$")
_TOKEN_RE = re.compile(r"^[0-9a-f]{8,32}$")

# cgroup 路径 → 归属
_SYS_UNIT_CG = re.compile(r"^/system\.slice/(?:[^/]+\.slice/)*([^/]+\.service)(?:/|$)")
_USER_UNIT_CG = re.compile(
    r"^/user\.slice/user-(\d+)\.slice/user@\1\.service/(?:[^/]+\.slice/)*([^/]+\.service)(?:/|$)")
_DOCKER_CG = re.compile(r"docker[-/]([0-9a-f]{12,64})(?:\.scope)?(?:/|$)")

# 状态字：systemd 的 ActiveState（auto-restart 单独拎出来：起来就崩、在反复重启）/ docker 的 State.Status
_STOPPED_STATES = ("inactive", "failed", "exited", "created", "dead")
_UP_STATES = ("active", "activating", "reloading", "running")

# ---------------------------------------------------------------------------
# 远端脚本 ①：检测（只读）
# ---------------------------------------------------------------------------
# 输出 KEY=VALUE：
#   UID / PRIV(root|sudo|none) / MEM_AVAIL_KIB / STALE_TOKEN / STALE_AGE / DOCKER(ok|sudo|noaccess)
#   UNIT=<system|user>|<kind>|<单元名>|<内存 KiB>
#   CTR=<容器 ID>|<容器名>|<kind 或空>|<内存 KiB>|<空 / rm（带 --rm）/ managed（编排系统管着）>
#   PROC=<pid>|<uid>|<kind>|<cgroup>|<进程内存 KiB>|<所在 cgroup 内存 KiB>|<账号名>
DETECT_SCRIPT = r'''
export LC_ALL=C
trap '' HUP PIPE
echo "BEGIN_AGENTS"
U=$(id -u 2>/dev/null)
echo "UID=$U"
if [ "$U" = "0" ]; then P=root
elif command -v sudo >/dev/null 2>&1 && sudo -n true </dev/null >/dev/null 2>&1; then P=sudo
else P=none
fi
echo "PRIV=$P"
awk '/^MemAvailable:/{print "MEM_AVAIL_KIB="$2}' /proc/meminfo 2>/dev/null
ST="$HOME/.devcenter_agents_paused"
if [ -f "$ST" ]; then
  A=$(sed -n 's/^AT=//p' "$ST" | head -n 1)
  echo "STALE_TOKEN=$(sed -n 's/^TOKEN=//p' "$ST" | head -n 1)"
  echo "STALE_AGE=$(( $(date +%s) - ${A:-0} ))"
fi
[ -n "$XDG_RUNTIME_DIR" ] || export XDG_RUNTIME_DIR="/run/user/$U"

lower() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
# 进程所在的 cgroup（v2 优先；纯 v1 用 name=systemd 那一行）
cg_of() {
  c=$(sed -n 's/^0::\(.*\)$/\1/p' "/proc/$1/cgroup" 2>/dev/null | head -n 1)
  [ -n "$c" ] || c=$(sed -n 's/^[0-9]*:name=systemd:\(.*\)$/\1/p' "/proc/$1/cgroup" 2>/dev/null | head -n 1)
  printf '%s' "$c"
}
# 这个进程所在 cgroup 里所有进程的常驻内存之和（KiB）；找不到 cgroup 就只算它自己
cg_rss() {
  c=$(cg_of "$1"); f=""
  if [ -n "$c" ] && [ "$c" != "/" ]; then
    for b in /sys/fs/cgroup /sys/fs/cgroup/unified /sys/fs/cgroup/systemd; do
      if [ -f "$b$c/cgroup.procs" ]; then f="$b$c/cgroup.procs"; break; fi
    done
  fi
  if [ -n "$f" ]; then
    for q in $(cat "$f" 2>/dev/null); do
      awk '/^VmRSS:/{print $2}' "/proc/$q/status" 2>/dev/null
    done | awk '{s+=$1} END{print s+0}'
  else
    awk '/^VmRSS:/{v=$2} END{print v+0}' "/proc/$1/status" 2>/dev/null || echo 0
  fi
}
# 在跑的服务里认出助手，每行「kind|单元名|MainPID」。ExecStart 只在这里匹配，不输出
units_of() {
  systemctl $1 show -p Id -p SubState -p MainPID -p ExecStart '*.service' </dev/null 2>/dev/null | awk '
    function flush() {
      if (id != "" && ss == "running") {
        n = tolower(id); e = tolower(ex); k = ""
        if (n ~ /openclaw|clawdbot|moltbot/) k = "openclaw"
        else if (n ~ /hermes-gateway|hermes-agent/) k = "hermes"
        else if (n ~ /hermes/ && e ~ /gateway|hermes_cli|hermes-agent/) k = "hermes"
        else if (e ~ /openclaw|clawdbot|moltbot/ && e ~ /gateway/) k = "openclaw"
        else if (e ~ /hermes_cli|hermes-agent|[\/]hermes / && e ~ /gateway/) k = "hermes"
        if (k != "") print k "|" id "|" pid
      }
      id = ""; ss = ""; pid = 0; ex = ""
    }
    /^$/ { flush(); next }
    /^Id=/ { id = substr($0, 4) }
    /^SubState=/ { ss = substr($0, 10) }
    /^MainPID=/ { pid = substr($0, 9) }
    /^ExecStart=/ { ex = ex " " substr($0, 11) }
    END { flush() }'
}

if command -v systemctl >/dev/null 2>&1; then
  for scope in system user; do
    opt=""
    [ "$scope" = "user" ] && opt="--user"
    units_of "$opt" | while IFS='|' read -r k u m; do
      r=0
      if [ "${m:-0}" -gt 0 ] 2>/dev/null; then r=$(cg_rss "$m"); fi
      echo "UNIT=$scope|$k|$u|$r"
    done
  done
fi

D=""
if command -v docker >/dev/null 2>&1; then
  if docker ps -q </dev/null >/dev/null 2>&1; then D="docker"; echo "DOCKER=ok"
  elif [ "$P" != "none" ] && sudo -n docker ps -q </dev/null >/dev/null 2>&1; then D="sudo -n docker"; echo "DOCKER=sudo"
  else echo "DOCKER=noaccess"
  fi
fi
if [ -n "$D" ]; then
  $D ps --no-trunc --format '{{.ID}}|{{.Names}}|{{.Image}}' </dev/null 2>/dev/null | while IFS='|' read -r id nm img; do
    k=""; r=0; fl=""
    case "$(lower "$nm|$img")" in
      *openclaw*|*clawdbot*|*moltbot*) k=openclaw ;;
      *hermes-agent*|*nousresearch/hermes*|*hermes-gateway*|hermes\|*) k=hermes ;;
    esac
    if [ -n "$k" ]; then
      ins=$($D inspect -f '{{.State.Pid}}|{{.HostConfig.AutoRemove}}|{{json .Config.Labels}}' "$id" </dev/null 2>/dev/null)
      case "$ins" in *\|true\|*) fl=rm ;; esac
      case "$ins" in *com.docker.swarm.*|*io.kubernetes.*) fl=managed ;; esac
      m=${ins%%\|*}
      if [ "${m:-0}" -gt 0 ] 2>/dev/null; then r=$(cg_rss "$m"); fi
    fi
    echo "CTR=$id|$nm|$k|$r|$fl"
  done
fi

# 命令行像网关的进程：只回传它挂在哪个 cgroup 下，命令行本身不回传。
# 壳、终端复用器、看日志的不算（真正的网关进程自己会被匹配到）
ps -eo pid=,uid=,args= 2>/dev/null | while read -r pid puid args; do
  k=""
  case "$(lower "$args")" in
    *openclaw*gateway*|*clawdbot*gateway*|*moltbot*gateway*|*gateway*openclaw*) k=openclaw ;;
    *hermes*gateway*|*gateway*hermes*) k=hermes ;;
  esac
  [ -n "$k" ] || continue
  a0=${args%% *}; a0=${a0##*/}
  case "$a0" in
    sh|bash|dash|ash|zsh|fish|-sh|-bash|-zsh|su|sudo|runuser|env|nohup|setsid|timeout) continue ;;
    tmux*|screen|SCREEN|ssh|scp|docker|docker-compose|podman|systemctl|journalctl) continue ;;
    tail|less|more|cat|head|grep|awk|sed|vi|vim|nvim|nano|watch|curl|wget) continue ;;
  esac
  r=$(awk '/^VmRSS:/{v=$2} END{print v+0}' "/proc/$pid/status" 2>/dev/null)
  nm=$(getent passwd "$puid" 2>/dev/null | cut -d: -f1)
  [ -n "$nm" ] || nm=$(id -nu "$puid" 2>/dev/null)
  echo "PROC=$pid|$puid|$k|$(cg_of "$pid")|${r:-0}|$(cg_rss "$pid")|$nm"
done
echo "END_AGENTS"
'''

# ---------------------------------------------------------------------------
# 暂停、恢复两段脚本共用的函数
# ---------------------------------------------------------------------------
_SVC_FUNCS = r'''
TO=""
command -v timeout >/dev/null 2>&1 && TO="timeout 90"
# ctl <scope> <uid> <账号> <1=要 sudo> <systemctl 的参数…>
ctl() {
  cs=$1; ci=$2; cn=$3; SU=""
  [ "$4" = "1" ] && SU="sudo -n"
  shift 4
  case "$cs" in
    system) $SU $TO systemctl "$@" ;;
    user) $TO systemctl --user "$@" ;;
    user-other)
      if command -v runuser >/dev/null 2>&1; then
        $SU runuser -u "$cn" -- env XDG_RUNTIME_DIR="/run/user/$ci" $TO systemctl --user "$@"
      else
        $SU sudo -n -u "$cn" env XDG_RUNTIME_DIR="/run/user/$ci" $TO systemctl --user "$@"
      fi ;;
  esac </dev/null 2>/dev/null
}
# dk <1=要 sudo> <docker 的参数…>
dk() {
  SU=""
  [ "$1" = "1" ] && SU="sudo -n"
  shift
  $SU $TO docker "$@" </dev/null 2>/dev/null
}
# state_of <scope> <uid> <账号> <1=要 sudo> <名字>：systemd 的 ActiveState / docker 的 State.Status
state_of() {
  if [ "$1" = "docker" ]; then
    dk "$4" inspect -f '{{.State.Status}}' "$5"
  else
    ctl "$1" "$2" "$3" "$4" show -p ActiveState -p SubState "$5" | awk -F= '
      $1 == "ActiveState" { a = $2 }
      $1 == "SubState" { s = $2 }
      END { print (s == "auto-restart" ? s : a) }'
  fi
}
# turn <start|stop> <scope> <uid> <账号> <1=要 sudo> <名字>
turn() {
  act=$1; shift
  if [ "$1" = "docker" ]; then
    if [ "$act" = "stop" ]; then dk "$4" stop -t 30 "$5" >/dev/null; else dk "$4" start "$5" >/dev/null; fi
  else
    ctl "$1" "$2" "$3" "$4" "$act" "$5" >/dev/null
  fi
}
'''

# ---------------------------------------------------------------------------
# 远端脚本 ②：恢复（也会原样存到服务器上，给保险进程用）
# ---------------------------------------------------------------------------
# 用法：sh 脚本 [令牌|any]。只恢复令牌对得上的那次暂停（any = 不管是哪次留下的）。
# 输出：WAS=<scope>|<名字>|<恢复前的状态>（已经在跑 = 跑分途中被别的程序拉起来过）
#       RESUMED=<scope>|<名字>|<起来 3 秒后的状态>
RESUME_SCRIPT = r'''
# DevCenter 跑分：恢复跑分前暂停的常驻 AI 助手（OpenClaw / Hermes）
export LC_ALL=C
trap '' HUP PIPE
echo "BEGIN_AGENTS_RESUME"
U=$(id -u 2>/dev/null)
[ -n "$XDG_RUNTIME_DIR" ] || export XDG_RUNTIME_DIR="/run/user/$U"
ST="$HOME/.devcenter_agents_paused"
RS="$HOME/.devcenter_agents_resume.sh"
WANT="${1:-any}"
if [ ! -f "$ST" ]; then
  echo "RESUME_NONE=1"; echo "END_AGENTS_RESUME"; exit 0
fi
TOK=$(sed -n 's/^TOKEN=//p' "$ST" | head -n 1)
if [ "$WANT" != "any" ] && [ "$WANT" != "$TOK" ]; then
  echo "RESUME_OTHER=1"; echo "END_AGENTS_RESUME"; exit 0
fi
# 立个牌子：暂停脚本要是还没停完（中途断网又重连了），看见它就不再往下停
echo "RESUMING=1" >> "$ST"
# 撤掉保险进程；自己就是保险进程（或它的子进程）时跳过
WD=$(sed -n 's/^WATCHDOG=//p' "$ST" | head -n 1)
if [ -n "$WD" ] && [ "$WD" != "$$" ] && [ "$WD" != "$PPID" ] && [ -r "/proc/$WD/cmdline" ] \
   && tr '\0' ' ' < "/proc/$WD/cmdline" | grep -q devcenter_agents_resume; then
  kill -TERM -- "-$WD" 2>/dev/null || kill -TERM "$WD" 2>/dev/null
  echo "WATCHDOG_STOPPED=1"
fi
''' + _SVC_FUNCS + r'''
# 倒着起：先停的后起（docker 里一般是被依赖的先建）
L=$(grep '^T=' "$ST" | sed 's/^T=//' | awk '{a[NR] = $0} END {for (i = NR; i > 0; i--) print a[i]}')
printf '%s\n' "$L" | while IFS='|' read -r scope uid user name sudo; do
  [ -n "$name" ] || continue
  echo "WAS=$scope|$name|$(state_of "$scope" "$uid" "$user" "$sudo" "$name")"
  turn start "$scope" "$uid" "$user" "$sudo" "$name"
done
sleep 3
printf '%s\n' "$L" | while IFS='|' read -r scope uid user name sudo; do
  [ -n "$name" ] || continue
  st=$(state_of "$scope" "$uid" "$user" "$sudo" "$name")
  case "$st" in
    active|activating|reloading|running) ;;
    *)
      # 连着失败几次 systemd 会拒绝再起：清掉计数再试一次
      [ "$scope" = "docker" ] || ctl "$scope" "$uid" "$user" "$sudo" reset-failed "$name" >/dev/null
      turn start "$scope" "$uid" "$user" "$sudo" "$name"
      sleep 3
      st=$(state_of "$scope" "$uid" "$user" "$sudo" "$name") ;;
  esac
  echo "RESUMED=$scope|$name|$st"
done
rm -f "$ST" "$RS"
echo "END_AGENTS_RESUME"
'''

# ---------------------------------------------------------------------------
# 远端脚本 ③：暂停（先留好恢复手段，再动手停）
# ---------------------------------------------------------------------------
# 占位符由 build_pause_script() 替换：令牌、保险期限（秒）、恢复脚本（base64）、要停的清单
# 输出：PAUSED=<scope>|<名字>|<状态>；没去停的状态写原因：transient / needed-by:<单元名>
PAUSE_TEMPLATE = r'''
# DevCenter 跑分：暂停常驻 AI 助手（OpenClaw / Hermes）
export LC_ALL=C
trap '' HUP PIPE
echo "BEGIN_AGENTS_PAUSE"
U=$(id -u 2>/dev/null)
[ -n "$XDG_RUNTIME_DIR" ] || export XDG_RUNTIME_DIR="/run/user/$U"
ST="$HOME/.devcenter_agents_paused"
RS="$HOME/.devcenter_agents_resume.sh"
awk '/^MemAvailable:/{print "MEM_BEFORE_KIB="$2}' /proc/meminfo 2>/dev/null
umask 077
if [ -f "$ST" ]; then
  echo "PAUSE_ABORT=上次的暂停记录还在"; echo "END_AGENTS_PAUSE"; exit 0
fi
# ① 恢复脚本放到服务器上：保险进程到点要执行它
if ! echo '__RESUME_B64__' | base64 -d > "$RS" 2>/dev/null; then
  rm -f "$RS"; echo "PAUSE_ABORT=写不了恢复脚本（磁盘满了？）"; echo "END_AGENTS_PAUSE"; exit 0
fi
# ② 记下要停哪些：停到一半出了事，也知道该恢复谁
if ! {
  echo "TOKEN=__TOKEN__"
  echo "AT=$(date +%s)"
__ENTRY_LINES__
} > "$ST" 2>/dev/null || ! grep -q '^T=' "$ST" 2>/dev/null; then
  rm -f "$ST" "$RS"; echo "PAUSE_ABORT=写不了暂停记录（磁盘满了？）"; echo "END_AGENTS_PAUSE"; exit 0
fi
# ③ 保险：到期限还没被正常恢复，就自己恢复
if command -v setsid >/dev/null 2>&1; then
  setsid nohup sh -c "sleep __DEADLINE__; sh \"$RS\" __TOKEN__" >/dev/null 2>&1 </dev/null &
else
  nohup sh -c "sleep __DEADLINE__; sh \"$RS\" __TOKEN__" >/dev/null 2>&1 </dev/null &
fi
echo "WATCHDOG=$!" >> "$ST"
echo "WATCHDOG_OK=1"
''' + _SVC_FUNCS + r'''
# 有人已经在恢复了（中途断网，面板重连回来恢复）：别再往下停
given_up() {
  grep -q '^TOKEN=__TOKEN__$' "$ST" 2>/dev/null || return 0
  grep -q '^RESUMING=' "$ST" 2>/dev/null
}
# ④ 逐个停
grep '^T=' "$ST" | sed 's/^T=//' | while IFS='|' read -r scope uid user name sudo; do
  given_up && break
  if [ "$scope" != "docker" ]; then
    # 停了拉不回来的不停：临时服务停了就没了；有在跑的服务依赖它，会被连带停掉又带不起来
    pr=$(ctl "$scope" "$uid" "$user" "$sudo" show -p Transient -p RequiredBy -p RequisiteOf -p BoundBy -p ConsistsOf "$name")
    if printf '%s\n' "$pr" | grep -q '^Transient=yes'; then
      echo "PAUSED=$scope|$name|transient"; continue
    fi
    need=""
    for d in $(printf '%s\n' "$pr" | awk -F= '$1 != "Transient" {print $2}'); do
      grep -qF "|$d|" "$ST" 2>/dev/null && continue
      case "$(state_of "$scope" "$uid" "$user" "$sudo" "$d")" in
        active|activating|reloading) need=$d; break ;;
      esac
    done
    if [ -n "$need" ]; then
      echo "PAUSED=$scope|$name|needed-by:$need"; continue
    fi
  fi
  turn stop "$scope" "$uid" "$user" "$sudo" "$name"
  if given_up; then
    turn start "$scope" "$uid" "$user" "$sudo" "$name"; break
  fi
  echo "PAUSED=$scope|$name|$(state_of "$scope" "$uid" "$user" "$sudo" "$name")"
done
sleep 2        # 内核把腾出来的内存记进「可用」要一会儿
awk '/^MemAvailable:/{print "MEM_AFTER_KIB="$2}' /proc/meminfo 2>/dev/null
echo "END_AGENTS_PAUSE"
'''


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _mb(kib):
    return None if not kib else int(round(kib / 1024.0))


def _short(e, limit=200):
    text = re.sub(r"\s+", " ", str(e).strip() or type(e).__name__)
    return text[:limit]


def _kv(out):
    data = {}
    for line in (out or "").splitlines():
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            data.setdefault(k.strip(), v.strip())
    return data


def _lines(out, prefix):
    return [line.strip()[len(prefix):] for line in (out or "").splitlines()
            if line.strip().startswith(prefix)]


def parse_detect(out):
    kv = _kv(out)
    info = {
        "uid": _int(kv.get("UID")),
        "priv": kv.get("PRIV") if kv.get("PRIV") in ("root", "sudo", "none") else "none",
        "mem_avail_kib": _int(kv.get("MEM_AVAIL_KIB")),
        "docker": kv.get("DOCKER") or "none",
        "stale": None,
        "units": [], "containers": [], "procs": [],
    }
    if "STALE_TOKEN" in kv:
        info["stale"] = {"token": kv.get("STALE_TOKEN") or "", "age_sec": _int(kv.get("STALE_AGE"))}
    for v in _lines(out, "UNIT="):
        p = v.split("|")
        if len(p) >= 4 and p[0] in ("system", "user") and p[1] in KINDS:
            info["units"].append({"scope": p[0], "kind": p[1], "name": p[2], "rss_kib": _int(p[3]) or 0})
    for v in _lines(out, "CTR="):
        p = v.split("|")
        if len(p) >= 4 and p[0]:
            info["containers"].append({"id": p[0], "name": p[1], "kind": p[2] if p[2] in KINDS else "",
                                       "rss_kib": _int(p[3]) or 0, "flag": p[4] if len(p) > 4 else ""})
    for v in _lines(out, "PROC="):
        p = v.split("|")
        if len(p) >= 7 and p[2] in KINDS:
            info["procs"].append({"pid": _int(p[0]), "uid": _int(p[1]), "kind": p[2], "cgroup": p[3],
                                  "rss_kib": _int(p[4]) or 0, "cg_rss_kib": _int(p[5]) or 0,
                                  "user": p[6]})
    return info


def unit_kind_by_name(name):
    n = (name or "").lower()
    if "openclaw" in n or "clawdbot" in n or "moltbot" in n:
        return "openclaw"
    if "hermes" in n:
        return "hermes"
    return ""


def plan_targets(info):
    """检测结果 → (要停的, 只报告不动的)。

    要停的：[{kind, scope, name, uid, user, sudo, rss_kib}]
        scope：system / user（当前账号）/ user-other（其他账号，root 或免密 sudo 才能停）/ docker
        user（账号名）只用来拼命令，不进结果
    只报告的：[{kind, label, where, why, mem_mb}]
    """
    uid = info.get("uid")
    priv = info.get("priv") or "none"
    can_root = priv in ("root", "sudo")
    targets, others = [], []
    seen, covered = set(), set()
    plain = {}                       # 普通进程：同一种助手的几个进程合成一行，内存加起来

    def add_target(t):
        key = (t["scope"], t.get("uid"), t["name"])
        if key in seen:
            return
        seen.add(key)
        targets.append(t)

    def add_other(kind, where, why, rss_kib, key=None):
        key = key or (kind, where)
        if key in covered:
            return
        covered.add(key)
        others.append({"kind": kind, "label": KIND_LABELS.get(kind, kind), "where": where,
                       "why": why, "mem_mb": _mb(rss_kib)})

    for u in info.get("units") or []:
        if not _UNIT_RE.match(u["name"] or ""):
            add_other(u["kind"], "服务 " + (u["name"] or "?"), "服务名里有看不懂的字符，没动它", u["rss_kib"])
            continue
        if u["scope"] == "system":
            if can_root:
                add_target({"kind": u["kind"], "scope": "system", "name": u["name"], "uid": 0,
                            "user": "", "sudo": priv == "sudo", "rss_kib": u["rss_kib"]})
            else:
                add_other(u["kind"], "系统服务 " + u["name"],
                          "停系统服务要 root 或免密 sudo，面板用的这个账号都没有，没动它", u["rss_kib"],
                          key=("system", u["name"]))
        else:
            add_target({"kind": u["kind"], "scope": "user", "name": u["name"], "uid": uid,
                        "user": "", "sudo": False, "rss_kib": u["rss_kib"]})

    docker_ok = info.get("docker") in ("ok", "sudo")
    for c in info.get("containers") or []:
        if not c["kind"]:
            continue
        if not _CTR_RE.match(c["name"] or ""):
            add_other(c["kind"], "Docker 容器", "容器名里有看不懂的字符，没动它", c["rss_kib"])
            continue
        if c.get("flag") == "managed":
            add_other(c["kind"], "Docker 容器 " + c["name"],
                      "由 Swarm / Kubernetes 管着，停了它会另起一个，没动它", c["rss_kib"])
            continue
        if c.get("flag") == "rm":
            # 服务里跑 docker run --rm 的：停服务就等于停了它，起服务会重新建，不用单独说
            if not any(t["kind"] == c["kind"] and t["scope"] != "docker" for t in targets):
                add_other(c["kind"], "Docker 容器 " + c["name"],
                          "起的时候带了 --rm，一停就会被删掉，没动它", c["rss_kib"])
            continue
        add_target({"kind": c["kind"], "scope": "docker", "name": c["name"], "uid": None, "user": "",
                    "sudo": info.get("docker") == "sudo", "rss_kib": c["rss_kib"]})

    for p in info.get("procs") or []:
        cg = p.get("cgroup") or ""
        kind = p["kind"]
        m = _SYS_UNIT_CG.match(cg)
        if m:
            unit = m.group(1)
            if ("system", 0, unit) in seen or ("system", unit) in covered:
                continue
            add_other(kind, "系统服务 %s 里" % unit,
                      "看不出这个服务是它专用的（可能是 pm2 / supervisor 之类托管的），停了可能连带别的程序，没动它",
                      p["rss_kib"], key=("system", unit))
            continue
        m = _USER_UNIT_CG.match(cg)
        if m:
            puid, unit = int(m.group(1)), m.group(2)
            if puid == uid:
                if ("user", uid, unit) in seen:
                    continue
                add_other(kind, "用户服务 %s 里" % unit,
                          "看不出这个服务是它专用的，停了可能连带别的程序，没动它", p["rss_kib"], key=("user", unit))
                continue
            if ("user-other", puid, unit) in seen or ("user-other", puid, unit) in covered:
                continue
            if not unit_kind_by_name(unit) or not _UNIT_RE.match(unit):
                add_other(kind, "其他账号的服务 %s 里" % unit,
                          "看不出这个服务是它专用的，停了可能连带别的程序，没动它", p["rss_kib"],
                          key=("user-other", puid, unit))
            elif not can_root:
                add_other(kind, "其他账号的用户服务 %s" % unit,
                          "停别的账号的服务要 root 或免密 sudo，没动它", p["cg_rss_kib"] or p["rss_kib"],
                          key=("user-other", puid, unit))
            elif not _USER_RE.match(p.get("user") or ""):
                add_other(kind, "其他账号的用户服务 %s" % unit, "查不到这个服务属于哪个账号，没动它",
                          p["cg_rss_kib"] or p["rss_kib"], key=("user-other", puid, unit))
            else:
                add_target({"kind": kind, "scope": "user-other", "name": unit, "uid": puid,
                            "user": p["user"], "sudo": priv == "sudo",
                            "rss_kib": p["cg_rss_kib"] or p["rss_kib"]})
            continue
        m = _DOCKER_CG.search(cg)
        if m:
            cid = m.group(1)
            c = next((c for c in info.get("containers") or []
                      if c["id"].startswith(cid) or cid.startswith(c["id"])), None)
            if c and c["kind"]:
                continue
            if not docker_ok:
                add_other(kind, "Docker 容器里", "这个账号没有权限操作 Docker，没动它", p["rss_kib"],
                          key=("docker", cid[:12]))
            else:
                add_other(kind, "Docker 容器 %s 里" % (c["name"] if c else cid[:12]),
                          "从名字看不出容器是它专用的，停了可能连带别的程序，没动它", p["rss_kib"],
                          key=("docker", cid[:12]))
            continue
        if "kubepods" in cg or "containerd" in cg:
            add_other(kind, "容器编排（Kubernetes 等）里", "交给编排系统管的，没动它", p["rss_kib"],
                      key=("k8s", cg))
            continue
        if "libpod" in cg:
            add_other(kind, "Podman 容器里", "目前只会停 Docker 容器，没动它", p["rss_kib"],
                      key=("podman", cg))
            continue
        plain[kind] = plain.get(kind, 0) + (p["rss_kib"] or 0)
    for kind in sorted(plain):
        add_other(kind, "普通进程",
                  "不是用服务方式启动的（可能在 tmux / screen / nohup 里），停了没法原样拉起来，没动它", plain[kind])
    return targets, others


def public_target(t):
    """存盘 / 给前端看的样子：不带账号名、uid、进程号。"""
    return {"kind": t["kind"], "label": KIND_LABELS.get(t["kind"], t["kind"]),
            "scope": t["scope"], "where": SCOPE_LABELS.get(t["scope"], t["scope"]),
            "name": t["name"], "mem_mb": _mb(t.get("rss_kib"))}


def public_item(i):
    kind = unit_kind_by_name(i.get("name"))
    return {"kind": kind, "label": KIND_LABELS.get(kind, i.get("name") or "?"),
            "scope": i.get("scope"), "where": SCOPE_LABELS.get(i.get("scope"), i.get("scope") or ""),
            "name": i.get("name"), "state": i.get("state") or "", "ok": bool(i.get("ok"))}


def describe(t):
    return "%s（%s %s）" % (KIND_LABELS.get(t["kind"], t["kind"]),
                          SCOPE_LABELS.get(t["scope"], t["scope"]), t["name"])


def manual_command(item):
    """恢复失败时给用户看的手动命令（不含账号名：其他账号的服务只给提示）。"""
    name = shlex.quote(item.get("name") or "")
    scope = item.get("scope")
    if scope == "system":
        return "sudo systemctl start %s" % name
    if scope == "user":
        return "systemctl --user start %s" % name
    if scope == "docker":
        return "docker start %s" % name
    if scope == "user-other":
        return "用那个账号登录后执行 systemctl --user start %s" % name
    return ""


# ---------------------------------------------------------------------------
# 生成暂停脚本
# ---------------------------------------------------------------------------
def _check_target(t):
    scope = t.get("scope")
    name = t.get("name") or ""
    if scope in ("system", "user", "user-other"):
        if not _UNIT_RE.match(name):
            raise ValueError("服务名不合法: %r" % name)
    elif scope == "docker":
        if not _CTR_RE.match(name):
            raise ValueError("容器名不合法: %r" % name)
    else:
        raise ValueError("未知类型: %r" % scope)
    if scope == "user-other":
        if not _USER_RE.match(t.get("user") or "") or _int(t.get("uid")) is None:
            raise ValueError("账号不合法")


def build_pause_script(targets, token, deadline_sec):
    if not _TOKEN_RE.match(token or ""):
        raise ValueError("令牌不合法")
    lines = []
    for t in targets:
        _check_target(t)
        uid = "" if t.get("uid") is None else str(int(t["uid"]))
        entry = "T=%s|%s|%s|%s|%d" % (t["scope"], uid, t.get("user") or "", t["name"],
                                       1 if t.get("sudo") else 0)
        lines.append("  echo %s" % shlex.quote(entry))
    resume_b64 = base64.b64encode(RESUME_SCRIPT.encode("utf-8")).decode("ascii")
    return (PAUSE_TEMPLATE
            .replace("__RESUME_B64__", resume_b64)
            .replace("__ENTRY_LINES__", "\n".join(lines))
            .replace("__DEADLINE__", str(max(60, int(deadline_sec))))
            .replace("__TOKEN__", token))


def new_token():
    return uuid.uuid4().hex[:16]


def _skip_reason(state):
    """暂停脚本自己决定不停的：返回原因；真去停过的返回空串。"""
    if state == "transient":
        return "是 systemd-run 起的临时服务，一停就没了，没动它"
    if state.startswith("needed-by:"):
        return "别的服务依赖它（%s），停它会连带停掉那个，没动它" % state.split(":", 1)[1]
    return ""


def parse_pause(out):
    """items：[{scope, name, state, ok, skip}]。skip 非空 = 没去停，内容是原因。"""
    kv = _kv(out)
    items = []
    for v in _lines(out, "PAUSED="):
        p = v.split("|")
        if len(p) >= 3:
            st = p[2].strip()
            items.append({"scope": p[0], "name": p[1], "state": st, "ok": st in _STOPPED_STATES,
                          "skip": _skip_reason(st)})
    return {"done": "END_AGENTS_PAUSE" in (out or ""), "abort": kv.get("PAUSE_ABORT"),
            "watchdog": kv.get("WATCHDOG_OK") == "1",
            "mem_before_kib": _int(kv.get("MEM_BEFORE_KIB")),
            "mem_after_kib": _int(kv.get("MEM_AFTER_KIB")), "items": items}


def parse_resume(out):
    """items：[{scope, name, state, ok, was_up}]。was_up = 恢复之前它已经在跑了。"""
    kv = _kv(out)
    was = {}
    for v in _lines(out, "WAS="):
        p = v.split("|")
        if len(p) >= 3:
            was[(p[0], p[1])] = p[2].strip()
    items = []
    for v in _lines(out, "RESUMED="):
        p = v.split("|")
        if len(p) >= 3:
            st = p[2].strip()
            items.append({"scope": p[0], "name": p[1], "state": st, "ok": st in _UP_STATES,
                          "was_up": was.get((p[0], p[1])) in _UP_STATES})
    return {"done": "END_AGENTS_RESUME" in (out or ""), "none": kv.get("RESUME_NONE") == "1",
            "other": kv.get("RESUME_OTHER") == "1", "watchdog_stopped": kv.get("WATCHDOG_STOPPED") == "1",
            "items": items}


# ---------------------------------------------------------------------------
# 执行（run = bench._run，避免循环引用）
# ---------------------------------------------------------------------------
def _b64_cmd(script):
    return "echo %s | base64 -d" % shlex.quote(base64.b64encode(script.encode("utf-8")).decode("ascii"))


def detect(run, client):
    out, err, _ = run(client, _b64_cmd(DETECT_SCRIPT) + " | sh", timeout=90)
    if "BEGIN_AGENTS" not in out:
        raise RuntimeError("检测脚本没跑起来：%s" % _short(err or out or "无输出"))
    return parse_detect(out)


def pause(run, client, targets, token, deadline_sec):
    script = build_pause_script(targets, token, deadline_sec)
    out, err, _ = run(client, _b64_cmd(script) + " | sh", timeout=120 + 100 * len(targets))
    if "BEGIN_AGENTS_PAUSE" not in out:
        raise RuntimeError("暂停脚本没跑起来：%s" % _short(err or out or "无输出"))
    return parse_pause(out)


def resume(run, client, token=None):
    want = token if token and _TOKEN_RE.match(token) else "any"
    out, err, _ = run(client, _b64_cmd(RESUME_SCRIPT) + " | sh -s -- " + want, timeout=600)
    if "BEGIN_AGENTS_RESUME" not in out:
        raise RuntimeError("恢复脚本没跑起来：%s" % _short(err or out or "无输出"))
    return parse_resume(out)
