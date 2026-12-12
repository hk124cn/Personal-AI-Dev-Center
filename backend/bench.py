# -*- coding: utf-8 -*-
"""VPS 跑分采集：通过 SSH 在远端执行测试，采集原始指标。

三档 profile：
  quick    — 零依赖快速体检：CPU 粗测（gzip）+ 内存 + dd 磁盘 + 延迟 + 下载测速 + 抢占率，约 30 秒
  standard — quick 的全部 + YABS（fio 磁盘 / iperf3 带宽 / Geekbench 6 CPU），约 10 分钟
  full     — standard + NextTrace 路由 + IP 质量 + 流媒体解锁

v1.4.37 起的跑法（为什么这么改，详见 docs/bench-guide.md「跑不完怎么办」）：
  1. **先预检**：可用内存、swap、测试目录剩余空间、是不是内存盘（tmpfs）、CPU 架构、
     有没有 curl / timeout。按结果决定哪些项能跑，跑不动的直接跳过并写明原因。
     —— nice 管 CPU、ionice 管磁盘，**谁都管不住内存**：1GB 小鸡硬跑 Geekbench 6
     会把内存吃光，被 OOM 杀掉的可能是线上业务。
  2. **YABS 分段跑**：磁盘（fio）、带宽（iperf3）、CPU（Geekbench）各跑一次，
     每段结束就存一次盘。YABS 只在全部跑完时才写 JSON，一口气跑的话中途断了就全丢。
  3. **取消会真的停**：远端每段都用 `timeout` 包着跑并记下进程号，取消时整组杀掉，
     再删测试目录。（以前取消只断了浏览器，远端 YABS 还会接着跑满 30 分钟。）
  4. **测试目录不用 /tmp**：/tmp 可能是内存盘，在上面测的其实是内存速度，还占内存。
     优先 /var/tmp，其次家目录，都不行才用 /tmp。
  5. standard / full 也跑一遍 quick 的基础体检，所以低优先级下（不跑 iperf3）
     也有带宽、延迟和抢占率，Geekbench 被跳过时也有 CPU 粗测。

低优先级模式（low_priority=True）：
  用 `nice -n 19` + `ionice -c 3` 包裹执行，**会被子进程继承**，fio / Geekbench 全部自动降权。
  并且**不跑 iperf3**：它会把带宽打满，nice 管不住；带宽看基础体检里的下载测速。
"""
import base64
import io
import json
import os
import re
import shlex
import time

try:
    import paramiko
except ImportError:  # pragma: no cover
    paramiko = None

try:
    from backend import bench_agents as AGENTS
except ImportError:  # pragma: no cover  单独以脚本方式加载 bench.py 时
    import bench_agents as AGENTS

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
YABS_URL = "https://yabs.sh"

PROFILES = ("quick", "standard", "full")

# 低优先级：nice 19（最低）+ ionice idle class（磁盘 IO 最低优先级）
NICE_PREFIX = "nice -n 19 ionice -c 3"

# 轻量带宽测试目标（各下载约 25MB）。名字只能是字母数字（要拼进输出的 KEY）。
BANDWIDTH_TARGETS = [
    ("cloudflare", "https://speed.cloudflare.com/__down?bytes=25000000"),
    ("tele2", "https://speedtest.tele2.net/25MB.zip"),
]

# quick 档的延迟测试目标（TCP 443，纯 bash /dev/tcp，无需 ping）
# ⚠️ 目标必须**分组**，不能混在一起算中位数 —— 混了没有业务含义：
#   实测腾讯云首尔那台：到 1.1.1.1 anycast 只有 4ms（它就在首尔），
#   但到国内 119.29.29.29 要 41ms。混算中位数会得到「很快」的假象，
#   而用户真正在意的是**到国内**的延迟。
#   → 评分用国内组（D 组），国际组（I 组）单独展示用于判断是否绕路。
# 目标列表可配：config.json 的 `bench_latency_targets`（格式同上，group 字段区分）。
DEFAULT_LATENCY_TARGETS = [
    {"group": "domestic", "name": "阿里云DNS", "host": "223.5.5.5", "port": 443},
    {"group": "domestic", "name": "腾讯DNSPod", "host": "119.29.29.29", "port": 443},
    {"group": "domestic", "name": "114DNS", "host": "114.114.114.114", "port": 443},
    {"group": "intl", "name": "Cloudflare", "host": "1.1.1.1", "port": 443},
    {"group": "intl", "name": "Google", "host": "8.8.8.8", "port": 443},
]

# 延迟探测超时（秒）。超过这个值的都当成"不可达"丢弃。
LATENCY_TIMEOUT = 4

# 预检门槛。config.json 的 `bench_preflight` 里写同名字段可以覆盖（只认数字）。
DEFAULT_LIMITS = {
    # Geekbench 6 内存不够会直接失败（YABS 在 ≤1GB 的机器上失败后会提示「加 1GB swap」）。
    # 看的是 **MemAvailable**（已经扣掉线上业务占的），不算 swap：
    # 靠 swap 硬撑跑出来的分数不准，还会把磁盘 IO 拖满。
    "geekbench_min_avail_mb": 1536,
    # Geekbench 安装包下载 + 解压要占的空间
    "geekbench_min_free_gb": 1.0,
    # fio：每个任务 iodepth 64 × 块大小最大 1MB × 2 个任务 ≈ 128MB 缓冲
    "fio_min_avail_mb": 256,
    # fio 测试文件 2GB（ARM 上 YABS 用 512MB），再留 1GB 余量，别把盘写满影响线上
    "fio_min_free_gb": 3.0,
    "fio_min_free_gb_arm": 1.5,
    # 基础体检里 dd 写 64MB
    "dd_min_free_mb": 256,
}

# 每段的远端超时（秒）。到点 timeout 会把整个进程组杀掉，本地再多等 90 秒兜底。
SEGMENT_TIMEOUTS = {
    "base": 240,
    "yabs_disk": 900,
    "yabs_net": 900,
    "yabs_cpu": 1200,
}

SEGMENT_LABELS = {
    "base": "基础体检（CPU 粗测 / 内存 / 磁盘 dd / 延迟 / 下载测速 / 抢占率）",
    "yabs_disk": "磁盘深度测试（YABS · fio）",
    "yabs_net": "带宽压测（YABS · iperf3）",
    "yabs_cpu": "CPU 跑分（YABS · Geekbench 6）",
    "extra": "路由 / IP 质量 / 流媒体解锁",
}

# 每段 YABS 要的参数、以及从它的 JSON 里取哪一块
#   -f 跳过 fio · -i 跳过 iperf3 · -g 跳过 Geekbench · -n 跳过 IP 信息查询（只在第一段查一次）
YABS_SEGMENTS = {
    "yabs_disk": (["-i", "-g"], "fio"),
    "yabs_net": (["-f", "-g"], "iperf"),
    "yabs_cpu": (["-f", "-i"], "geekbench"),
}

GEEKBENCH_ARCHES = ("x86_64", "amd64", "aarch64", "arm64")


class BenchCancelled(Exception):
    """用户点了取消。"""


# ---------------------------------------------------------------------------
# 远端脚本：预检（纯 POSIX sh）
# ---------------------------------------------------------------------------
# 输出 KEY=VALUE。顺带建好本次的测试目录（mktemp -d，权限 700），
# 并清掉以前没删干净的测试目录（超过 6 小时的才删，正在跑的不会这么久）。
PREFLIGHT_SCRIPT = r'''
export LC_ALL=C
echo "BEGIN_PREFLIGHT"
echo "ARCH=$(uname -m 2>/dev/null)"
echo "CPU_CORES=$(grep -c '^processor' /proc/cpuinfo 2>/dev/null)"
awk '/^MemTotal:/{print "MEM_TOTAL_KIB="$2}
     /^MemAvailable:/{print "MEM_AVAIL_KIB="$2}
     /^SwapTotal:/{print "SWAP_TOTAL_KIB="$2}
     /^SwapFree:/{print "SWAP_FREE_KIB="$2}' /proc/meminfo 2>/dev/null
for c in bash curl wget timeout gzip seq fio iperf3; do
  if command -v "$c" >/dev/null 2>&1; then v=1; else v=0; fi
  echo "HAS_$(echo "$c" | tr 'a-z' 'A-Z')=$v"
done
if ionice -c 3 true >/dev/null 2>&1; then echo "IONICE_OK=1"; else echo "IONICE_OK=0"; fi
echo "LOAD1=$(cut -d' ' -f1 /proc/loadavg 2>/dev/null)"
echo "TMP_FS=$(stat -f -c %T /tmp 2>/dev/null)"

for d in /var/tmp "${HOME:-}" /tmp; do
  [ -n "$d" ] && [ -d "$d" ] || continue
  find "$d" -maxdepth 1 -type d -name '.devcenter_bench.*' -mmin +360 -exec rm -rf {} + 2>/dev/null
done
# v1.4.36 及以前留在 /tmp 的文件
find /tmp -maxdepth 1 \( -name '.devcenter_bench' -o -name '.devcenter_quick.sh' -o -name '.devcenter_yabs.json' \) \
  -mmin +60 -exec rm -f {} + 2>/dev/null

# 测试目录：/var/tmp → 家目录 → /tmp，跳过内存盘；全是内存盘才退而求其次
PICK=""; PICK_FS=""
for d in /var/tmp "${HOME:-}" /tmp; do
  [ -n "$d" ] && [ -d "$d" ] && [ -w "$d" ] || continue
  t=$(stat -f -c %T "$d" 2>/dev/null)
  case "$t" in tmpfs|ramfs) continue ;; esac
  PICK=$d; PICK_FS=$t; break
done
if [ -z "$PICK" ]; then
  for d in /var/tmp /tmp "${HOME:-}"; do
    [ -n "$d" ] && [ -d "$d" ] && [ -w "$d" ] || continue
    PICK=$d; PICK_FS=$(stat -f -c %T "$d" 2>/dev/null); break
  done
fi
W=""
[ -n "$PICK" ] && W=$(mktemp -d "$PICK/.devcenter_bench.XXXXXX" 2>/dev/null)
case "$PICK" in
  /var/tmp) K=/var/tmp ;;
  /tmp) K=/tmp ;;
  '') K= ;;
  *) K='~' ;;
esac
echo "WORK_KIND=$K"
echo "WORK_FS=$PICK_FS"
if [ -n "$W" ]; then
  echo "WORK_FREE_KIB=$(df -Pk "$W" 2>/dev/null | awk 'NR==2{print $4}')"
else
  echo "WORK_FREE_KIB="
fi
echo "WORK_DIR=$W"
echo "END_PREFLIGHT"
'''

# 取消 / 收尾：先确认 .pid 里那个进程真是本次的（命令行里带着测试目录），
# 再整组杀掉，最后删目录。不核对就杀的话，进程号可能已经被别的程序复用了。
KILL_CLEAN_SCRIPT = r'''
W=$1
case "$W" in */.devcenter_bench.*) ;; *) echo "CLEAN_SKIP"; exit 0 ;; esac
P=$(cat "$W/.pid" 2>/dev/null)
if [ -n "$P" ] && [ -r "/proc/$P/cmdline" ] && tr '\0' ' ' < "/proc/$P/cmdline" | grep -qF "$W"; then
  kill -TERM "$P" 2>/dev/null
  i=0
  while [ $i -lt 8 ] && kill -0 "$P" 2>/dev/null; do sleep 1; i=$((i+1)); done
  kill -KILL -- "-$P" 2>/dev/null
  kill -KILL "$P" 2>/dev/null
  echo "KILLED=$P"
fi
rm -rf -- "$W"
echo "CLEAN_OK"
'''

# ---------------------------------------------------------------------------
# 远端脚本：基础体检（bash；quick 档的全部，standard / full 也先跑它）
# ---------------------------------------------------------------------------
# 输出格式：每行 KEY=VALUE，本地解析。
QUICK_SCRIPT = r'''
set -u
export LC_ALL=C
WD=__WORKDIR__
echo "BEGIN_QUICK"

# ---- CPU 型号 / 核数 / 频率 ----
CPU_MODEL=$(grep -m1 "^model name" /proc/cpuinfo 2>/dev/null | cut -d: -f2- | sed 's/^ *//')
[ -z "$CPU_MODEL" ] && CPU_MODEL=$(grep -m1 "^Processor" /proc/cpuinfo 2>/dev/null | cut -d: -f2- | sed 's/^ *//')
CPU_CORES=$(grep -c "^processor" /proc/cpuinfo 2>/dev/null || echo 0)
CPU_FREQ=$(grep -m1 "cpu MHz" /proc/cpuinfo 2>/dev/null | cut -d: -f2 | tr -d ' ' | cut -d. -f1)
[ -z "$CPU_FREQ" ] && CPU_FREQ=$(awk '/cpu MHz/{print int($4); exit}' /proc/cpuinfo 2>/dev/null || echo 0)
echo "CPU_MODEL=$CPU_MODEL"
echo "CPU_CORES=$CPU_CORES"
echo "CPU_FREQ_MHZ=$CPU_FREQ"
# ---- 虚拟化类型 ----
# steal（宿主机抢 CPU）只在 **KVM/Xen 等虚拟化环境**才有意义；
# 物理机 / 容器（Aliyun 轻量、部分 OpenStack）恒为 0 —— 那不是"没被超售"，
# 而是**结构上不存在抢占**。分清楚，别误判。
VIRT=$(systemd-detect-virt 2>/dev/null || true)
if [ -z "$VIRT" ] && [ -r /sys/hypervisor/type ]; then
  VIRT=$(cat /sys/hypervisor/type 2>/dev/null || true)
fi
if [ -z "$VIRT" ]; then
  case "$(cat /proc/1/cgroup 2>/dev/null | head -1)" in
    *docker*|*lxc*|*container*) VIRT="container" ;;
    *) VIRT="none" ;;
  esac
fi
echo "VIRT_TYPE=${VIRT:-none}"

# ---- CPU steal（超售的直接证据） ----
# /proc/stat 第一行：user nice system idle iowait irq softirq steal
# ⚠️ 这里采的是**开机累计占比**，会被开机时长严重稀释：
#    机器开了 30 天、今天才开始被超售 → 累计占比几乎不动 → 看起来一直健康。
#    所以全部测试结束后再采一次，算**窗口内**的 steal 占比，那才是「当下有没有被抢」。
#    窗口里包含 CPU 粗测：vCPU 忙的时候才会被抢，闲着等网络时 steal 本来就是 0。
STEAL1=$(awk '/^cpu /{print $9; exit}' /proc/stat 2>/dev/null)
TOTAL1=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8+$9; exit}' /proc/stat 2>/dev/null)
if [ -n "${STEAL1:-}" ] && [ -n "${TOTAL1:-}" ] && [ "$TOTAL1" -gt 0 ]; then
  echo "CPU_STEAL_PCT=$(awk -v s="$STEAL1" -v t="$TOTAL1" 'BEGIN{printf "%.2f", s*100/t}')"
else
  echo "CPU_STEAL_PCT="
fi

# ---- 内存 ----
MEM_TOTAL=$(awk '/^MemTotal/{print $2; exit}' /proc/meminfo 2>/dev/null)
MEM_AVAIL=$(awk '/^MemAvailable/{print $2; exit}' /proc/meminfo 2>/dev/null)
SWAP_TOTAL=$(awk '/^SwapTotal/{print $2; exit}' /proc/meminfo 2>/dev/null)
echo "MEM_TOTAL_KIB=${MEM_TOTAL:-}"
echo "MEM_AVAIL_KIB=${MEM_AVAIL:-}"
echo "SWAP_TOTAL_KIB=${SWAP_TOTAL:-}"

# ---- CPU 粗测（零依赖：gzip 压一段固定数据，单核 3 次取中位数 + 全核并发 1 轮）----
# 数据是 `seq 1 2500000` 的输出（18,888,896 字节），每台机器完全一样，结果可以横向比。
# 先生成文件再压：边生成边压的话，单核机上 seq 和 gzip 抢同一个核、多核机不抢，没法比。
if [ "__CPU__" = "1" ] && [ -n "$WD" ]; then
  CF="$WD/cpu.dat"
  if seq 1 2500000 > "$CF" 2>/dev/null; then
    echo "CPU_LIGHT_BYTES=$(wc -c < "$CF" | tr -d ' ')"
    gzip -6 -c "$CF" > /dev/null 2>&1
    TIMEFORMAT=%R
    for I in 1 2 3; do
      T=$( { time gzip -6 -c "$CF" > /dev/null 2>&1; } 2>&1 )
      echo "CPU_LIGHT_T$I=$T"
    done
    N=${CPU_CORES:-1}
    case "$N" in ''|*[!0-9]*) N=1 ;; esac
    [ "$N" -lt 1 ] && N=1
    [ "$N" -gt 64 ] && N=64
    T=$( { time ( J=0; while [ $J -lt $N ]; do gzip -6 -c "$CF" > /dev/null 2>&1 & J=$((J+1)); done; wait ); } 2>&1 )
    echo "CPU_LIGHT_MULTI_N=$N"
    echo "CPU_LIGHT_MULTI_T=$T"
  fi
  rm -f "$CF"
fi

# ---- 磁盘顺序写 / 读（dd，64MB）----
# 用 oflag=direct 绕过 page cache；若文件系统不支持则退回普通写
# ⚠️ dd 输出有两种格式，必须都支持（coreutils 8.x 新旧都有）：
#   新: "67108864 bytes (67 MB, 64 MiB) copied, 0.172269 s, 390 MB/s"   ← 直接给了速度
#   旧: "64+0 records in / 64+0 records out / 67108864 bytes (67 MB) copied, 0.172269 s"
# 优先用新格式里直接给的 MB/s，取不到再自己用 秒数 算。
DF=""
[ "__DD__" = "1" ] && [ -n "$WD" ] && DF=$(df -Pk "$WD" 2>/dev/null | awk 'NR==2{print $4}')
if [ -z "${DF:-}" ] || [ "$DF" -lt 262144 ]; then
  echo "DISK_WRITE_MBPS="; echo "DISK_READ_MBPS="; echo "DISK_SKIP=1"
else
  DISK_BASE="$WD/dd.bin"
  sync
  DD_OUT=$(dd if=/dev/zero of="$DISK_BASE" bs=1M count=64 oflag=direct 2>&1 | tail -1)
  WB=$(echo "$DD_OUT" | sed -n 's/.*copied, \([0-9.]*\) s.*/\1/p')
  WS=$(echo "$DD_OUT" | sed -n 's/.*copied, \([0-9.]*\) s, \([0-9.]*\) MB\/s.*/\2/p')
  if [ -z "${WB:-}" ]; then
    DD_OUT=$(dd if=/dev/zero of="$DISK_BASE" bs=1M count=64 conv=fsync 2>&1 | tail -1)
    WB=$(echo "$DD_OUT" | sed -n 's/.*copied, \([0-9.]*\) s.*/\1/p')
    WS=$(echo "$DD_OUT" | sed -n 's/.*copied, \([0-9.]*\) s, \([0-9.]*\) MB\/s.*/\2/p')
  fi
  if [ -n "${WS:-}" ] && [ "$WS" != "0" ]; then
    echo "DISK_WRITE_MBPS=$WS"
  elif [ -n "${WB:-}" ] && [ "$WB" != "0" ]; then
    echo "DISK_WRITE_MBPS=$(awk -v s="$WB" 'BEGIN{printf "%.1f", 64/s}')"
  else
    echo "DISK_WRITE_MBPS="
  fi
  sync
  RD=$(dd if="$DISK_BASE" of=/dev/null bs=1M iflag=direct 2>&1 | tail -1)
  RB=$(echo "$RD" | sed -n 's/.*copied, \([0-9.]*\) s.*/\1/p')
  RS=$(echo "$RD" | sed -n 's/.*copied, \([0-9.]*\) s, \([0-9.]*\) MB\/s.*/\2/p')
  if [ -z "${RB:-}" ]; then
    RD=$(dd if="$DISK_BASE" of=/dev/null bs=1M 2>&1 | tail -1)
    RB=$(echo "$RD" | sed -n 's/.*copied, \([0-9.]*\) s.*/\1/p')
    RS=$(echo "$RD" | sed -n 's/.*copied, \([0-9.]*\) s, \([0-9.]*\) MB\/s.*/\2/p')
  fi
  if [ -n "${RS:-}" ] && [ "$RS" != "0" ]; then
    echo "DISK_READ_MBPS=$RS"
  elif [ -n "${RB:-}" ] && [ "$RB" != "0" ]; then
    echo "DISK_READ_MBPS=$(awk -v s="$RB" 'BEGIN{printf "%.1f", 64/s}')"
  else
    echo "DISK_READ_MBPS="
  fi
  rm -f "$DISK_BASE"
  echo "DISK_SKIP=0"
fi

# ---- TCP 延迟（bash /dev/tcp，无需 ping）----
# ⚠️ 两个坑，都踩过：
#  1) timeout 的秒数是**占位符**（__TSEC__），本文件是 Python 字符串不做 % 格式化，
#     之前直接写 `timeout %d` 会让远端执行 `timeout %d`（参数非法→立即失败→假延迟 3ms）
#  2) timeout 到点时 TIMEFORMAT 输出的就是超时秒数，那**不是延迟**，必须丢弃
#     （用 __TMS__ 毫秒阈值判断）
# 目标清单由 Python 侧动态生成填进来，按组打前缀：LAT_D_<host>_MS / LAT_I_<host>_MS
for T in __TARGETS__; do
  set -- $T
  G=$1; H=$2; P=$3
  R=$( { TIMEFORMAT=%R; time timeout __TSEC__ bash -c "exec 3<>/dev/tcp/$H/$P" 2>/dev/null; } 2>&1 )
  if [ -n "${R:-}" ] && [ "$R" != "0" ]; then
    MS=$(awk -v r="$R" 'BEGIN{printf "%.1f", r*1000}')
    # 丢弃超时值（>= 阈值毫秒说明连不上，不是延迟）
    if awk -v m="$MS" -v t="__TMS__" 'BEGIN{exit !(m+0 < t+0)}' 2>/dev/null; then
      echo "LAT_${G}_${H}_MS=$MS"
    fi
  fi
done

# ---- ICMP ping 备份（TCP 443 不通时，ICMP 往往还能用）----
if command -v ping >/dev/null 2>&1; then
  for T in __PING_TARGETS__; do
    set -- $T
    G=$1; H=$2
    P=$(timeout 6 ping -c 3 -W 2 "$H" 2>/dev/null | awk -F'/' '/rtt|round-trip/{print $(NF-1); exit}')
    if [ -n "${P:-}" ]; then
      echo "PING_${G}_${H}_MS=$(awk -v p="$P" 'BEGIN{printf "%.1f", p}')"
    fi
  done
fi

# ---- 轻量带宽（下载约 25MB，算 Mbps）----
# 目标清单由 Python 侧生成填进来，每项是「名字|网址」。
# 没有 curl 时用 wget：wget 不报速度，自己计时、数字节。
for T in __BW_TARGETS__; do
  NAME=${T%%|*}; URL=${T#*|}
  R=""
  if command -v curl >/dev/null 2>&1; then
    R=$(timeout 40 curl -s -o /dev/null -w "%{speed_download}" --max-time 35 "$URL" 2>/dev/null)
  elif command -v wget >/dev/null 2>&1 && [ -n "$WD" ]; then
    TT=$( { TIMEFORMAT=%R; time sh -c 'timeout 40 wget -q -O - "$1" 2>/dev/null | wc -c > "$2"' sh "$URL" "$WD/bw.n"; } 2>&1 )
    BY=$(tr -d ' ' < "$WD/bw.n" 2>/dev/null)
    rm -f "$WD/bw.n"
    R=$(awk -v b="${BY:-0}" -v t="${TT:-0}" 'BEGIN{ if (t > 0 && b > 1000000) printf "%.0f", b / t }')
  fi
  case "$R" in
    ''|*[!0-9.]*) ;;
    *) echo "BANDWIDTH_${NAME}_MBPS=$(awk -v b="$R" 'BEGIN{printf "%.1f", b*8/1000000}')";;
  esac
done

# ---- CPU steal 窗口采样（当下读数，比累计值准得多）----
# 窗口 = CPU 粗测 + 磁盘 dd + 网络测试全程（通常 20~40 秒）。
# 这个长度很重要：10Hz tick 下 20 秒 = 200 jiffies，3% steal = 6 个 jiffies，
# 精度足够；只有 2 秒的短窗口测不出 3% 这种量级。
STEAL2=$(awk '/^cpu /{print $9; exit}' /proc/stat 2>/dev/null)
TOTAL2=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8+$9; exit}' /proc/stat 2>/dev/null)
if [ -n "${STEAL1:-}" ] && [ -n "${STEAL2:-}" ] && [ -n "${TOTAL1:-}" ] && [ -n "${TOTAL2:-}" ] \
   && [ "$TOTAL2" -gt "$TOTAL1" ]; then
  echo "CPU_STEAL_WINDOW_PCT=$(awk -v s1="$STEAL1" -v s2="$STEAL2" -v t1="$TOTAL1" -v t2="$TOTAL2" 'BEGIN{printf "%.2f", (s2-s1)*100/(t2-t1)}')"
else
  echo "CPU_STEAL_WINDOW_PCT="
fi

echo "END_QUICK"
'''


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _ssh_connect(server):
    """建立 SSH 连接（与 sync.py 同口径：Ed25519 私钥）。"""
    if paramiko is None:
        raise RuntimeError("paramiko 未安装")
    key_path = os.path.expanduser(server["key_path"])
    key = paramiko.Ed25519Key.from_private_key_file(key_path)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=server["host"],
        port=server["port"],
        username=server["user"],
        pkey=key,
        timeout=30,
        banner_timeout=30,
        auth_timeout=30,
    )
    transport = client.get_transport()
    if transport:
        transport.set_keepalive(30)
    return client


def _close_channel(ch):
    try:
        ch.close()
    except Exception:
        pass


def _run(client, cmd, timeout=1800, cancel_event=None):
    """执行一条命令，返回 (stdout, stderr, returncode)。

    边跑边看：每 0.2 秒查一次取消和超时，并把输出读走（不读的话缓冲区满了远端会卡住）。
    取消 → 关掉通道并抛 BenchCancelled；超时 → 抛 TimeoutError。
    ⚠️ 关通道**不会**结束远端进程（没有 pty 就没有 SIGHUP），要靠 _kill_and_clean 去杀。
    """
    stdin, stdout, stderr = client.exec_command(cmd)
    ch = stdout.channel
    try:
        ch.shutdown_write()          # 远端如果读 stdin，立刻读到 EOF，不会傻等
    except Exception:
        pass
    out, err = [], []
    deadline = time.time() + timeout
    while True:
        got = False
        while ch.recv_ready():
            out.append(ch.recv(65536))
            got = True
        while ch.recv_stderr_ready():
            err.append(ch.recv_stderr(65536))
            got = True
        if (ch.exit_status_ready() or ch.closed) and not ch.recv_ready() and not ch.recv_stderr_ready():
            break
        if cancel_event is not None and cancel_event.is_set():
            _close_channel(ch)
            raise BenchCancelled("已取消")
        if time.time() > deadline:
            _close_channel(ch)
            raise TimeoutError("远端命令 %d 秒没结束" % timeout)
        if not got:
            time.sleep(0.2)
    try:
        rc = ch.recv_exit_status() if ch.exit_status_ready() else -1
    except Exception:
        rc = -1
    return (b"".join(out).decode("utf-8", "replace"),
            b"".join(err).decode("utf-8", "replace"), rc)


def _alive(client):
    try:
        t = client.get_transport()
        return t is not None and t.is_active()
    except Exception:
        return False


def _parse_kv(text):
    """解析 KEY=VALUE 行。"""
    data = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if not k or k.startswith("#"):
            continue
        data[k] = v.strip()
    return data


def _num(value):
    if value is None:
        return None
    value = str(value).strip()
    if value == "":
        return None
    try:
        f = float(value)
    except ValueError:
        return None
    return int(f) if f == int(f) and abs(f) < 1e15 else f


def _b64_cmd(script):
    return "echo %s | base64 -d" % shlex.quote(
        base64.b64encode(script.encode("utf-8")).decode("ascii"))


def _short(e, limit=240):
    text = str(e).strip() or type(e).__name__
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def fix_yabs_json(raw):
    """修 YABS 的 JSON 毛病。

    · 偶尔输出 `"ram":,`（键后面直接跟逗号、没有值）→ 补成 null
    · 没有 IPv4 也没有 IPv6 时会输出 `"iperf":]` → 补成空数组
    · 尾逗号
    """
    if not raw:
        return None
    text = raw.strip()
    # 有些版本会把整个 JSON 包在 ``` 或前后有杂讯，取最外层 {...}
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    text = re.sub(r'"(\w+)"\s*:\s*,', r'"\1": null,', text)
    text = re.sub(r'"(\w+)"\s*:\s*\]', r'"\1": []', text)
    text = re.sub(r',(\s*[}\]])', r'\1', text)      # 去掉尾逗号
    try:
        return json.loads(text)
    except ValueError:
        return None


def _limits(overrides=None):
    lim = dict(DEFAULT_LIMITS)
    for k, v in (overrides or {}).items():
        if k in lim and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            lim[k] = v
    return lim


# ---------------------------------------------------------------------------
# 预检
# ---------------------------------------------------------------------------
def _parse_preflight(out):
    kv = _parse_kv(out)
    has = {}
    for c in ("bash", "curl", "wget", "timeout", "gzip", "seq", "fio", "iperf3"):
        has[c] = kv.get("HAS_" + c.upper()) == "1"
    return {
        "arch": kv.get("ARCH") or "",
        "cores": _num(kv.get("CPU_CORES")),
        "mem_total_kib": _num(kv.get("MEM_TOTAL_KIB")),
        "mem_avail_kib": _num(kv.get("MEM_AVAIL_KIB")),
        "swap_total_kib": _num(kv.get("SWAP_TOTAL_KIB")),
        "swap_free_kib": _num(kv.get("SWAP_FREE_KIB")),
        "has": has,
        "ionice_ok": kv.get("IONICE_OK") == "1",
        "load1": _num(kv.get("LOAD1")),
        "tmp_fs": kv.get("TMP_FS") or "",
        "work_kind": kv.get("WORK_KIND") or "",
        "work_fs": kv.get("WORK_FS") or "",
        "work_free_kib": _num(kv.get("WORK_FREE_KIB")),
        # ⚠️ 真实路径里带着 SSH 用户名（/home/<用户>/…），只在内存里用，不进结果、不落盘
        "work_dir": kv.get("WORK_DIR") or "",
    }


def _preflight(client, cancel_event=None):
    out, err, _ = _run(client, _b64_cmd(PREFLIGHT_SCRIPT) + " | sh", timeout=90,
                       cancel_event=cancel_event)
    if "BEGIN_PREFLIGHT" not in out:
        raise RuntimeError("预检脚本没跑起来：%s" % _short(err or out or "无输出"))
    return _parse_preflight(out)


def _mb(kib):
    return None if kib is None else kib / 1024.0


def _gb(kib):
    return None if kib is None else kib / 1024.0 / 1024.0


def _is_memfs(fs):
    return (fs or "").lower() in ("tmpfs", "ramfs")


def public_preflight(pre):
    """预检结果里可以存盘、给前端看的部分（不含测试目录的真实路径）。"""
    def r1(v):
        return None if v is None else round(v, 1)
    return {
        "arch": pre.get("arch") or "",
        "cores": pre.get("cores"),
        "mem_total_mb": None if pre.get("mem_total_kib") is None else int(_mb(pre["mem_total_kib"])),
        "mem_avail_mb": None if pre.get("mem_avail_kib") is None else int(_mb(pre["mem_avail_kib"])),
        "swap_total_mb": None if pre.get("swap_total_kib") is None else int(_mb(pre["swap_total_kib"])),
        "swap_free_mb": None if pre.get("swap_free_kib") is None else int(_mb(pre["swap_free_kib"])),
        "work_dir": pre.get("work_kind") or "",
        "work_fs": pre.get("work_fs") or "",
        "work_free_gb": r1(_gb(pre.get("work_free_kib"))),
        "tmp_fs": pre.get("tmp_fs") or "",
        "load1": pre.get("load1"),
        "ionice_ok": bool(pre.get("ionice_ok")),
        "tools": dict(pre.get("has") or {}),
    }


def plan_segments(profile, low_priority, pre, limits=None):
    """按预检结果排出要跑的段。

    返回 [{"key", "label", "status": "pending"|"skipped", "reason"}, ...]，顺序就是执行顺序：
    基础体检 → 磁盘 → 带宽 → CPU（Geekbench 最吃内存、最容易出事，放最后）→ 附加项。
    """
    lim = _limits(limits)
    segs = []

    def seg(key, reason=None):
        segs.append({"key": key, "label": SEGMENT_LABELS[key],
                     "status": "skipped" if reason else "pending", "reason": reason})

    seg("base")
    if profile == "quick":
        return segs

    has = pre.get("has") or {}
    avail_mb = _mb(pre.get("mem_avail_kib"))
    free_gb = _gb(pre.get("work_free_kib"))
    arch = (pre.get("arch") or "").lower()
    is_arm = arch.startswith("aarch64") or arch.startswith("arm")

    missing = []
    if not has.get("bash"):
        missing.append("bash")
    if not (has.get("curl") or has.get("wget")):
        missing.append("curl / wget")
    if not has.get("timeout"):
        missing.append("timeout（coreutils）")
    if missing:
        block = "缺少 %s，跑不了 YABS" % "、".join(missing)
    elif not pre.get("work_dir"):
        block = "找不到可写的测试目录"
    else:
        block = None

    # ---- 磁盘（fio）----
    need_gb = lim["fio_min_free_gb_arm"] if is_arm else lim["fio_min_free_gb"]
    if block:
        seg("yabs_disk", block)
    elif _is_memfs(pre.get("work_fs")):
        seg("yabs_disk", "能写的目录只有内存盘（%s），在上面测的是内存速度，不是磁盘" % pre.get("work_fs"))
    elif free_gb is not None and free_gb < need_gb:
        seg("yabs_disk", "测试目录只剩 %.1f GB，fio 要写 %s 的测试文件，至少要留 %.1f GB"
            % (free_gb, "512MB" if is_arm else "2GB", need_gb))
    elif avail_mb is not None and avail_mb < lim["fio_min_avail_mb"]:
        seg("yabs_disk", "可用内存只有 %d MB，fio 至少要 %d MB" % (avail_mb, lim["fio_min_avail_mb"]))
    else:
        seg("yabs_disk")

    # ---- 带宽（iperf3）----
    if low_priority:
        seg("yabs_net", "低优先级模式不压带宽（iperf3 会把带宽打满，nice 管不住）；"
                        "带宽看基础体检里的下载测速")
    elif block:
        seg("yabs_net", block)
    else:
        seg("yabs_net")

    # ---- CPU（Geekbench 6）----
    if block:
        seg("yabs_cpu", block)
    elif arch and arch not in GEEKBENCH_ARCHES:
        seg("yabs_cpu", "Geekbench 6 只支持 x86_64 / aarch64（这台是 %s）；CPU 看基础体检里的粗测" % arch)
    elif avail_mb is None:
        seg("yabs_cpu", "读不到可用内存，保险起见不跑 Geekbench；CPU 看基础体检里的粗测")
    elif avail_mb < lim["geekbench_min_avail_mb"]:
        seg("yabs_cpu", "可用内存 %d MB，Geekbench 6 至少要 %d MB，硬跑可能把线上业务挤掉；"
                        "CPU 看基础体检里的粗测" % (avail_mb, lim["geekbench_min_avail_mb"]))
    elif free_gb is not None and free_gb < lim["geekbench_min_free_gb"]:
        seg("yabs_cpu", "测试目录只剩 %.1f GB，放不下 Geekbench 安装包（约 %.1f GB）"
            % (free_gb, lim["geekbench_min_free_gb"]))
    else:
        seg("yabs_cpu")

    if profile == "full":
        seg("extra")
    return segs


# ---------------------------------------------------------------------------
# 远端执行的公共包装
# ---------------------------------------------------------------------------
def _runner(workdir, argv, timeout_sec, low_priority, pre):
    """把一条远端命令包成「取消得掉」的形态：

        cd W && sh -c 'echo $$ > "$1"; shift; exec "$@"' sh W/.pid \\
            timeout -k 15 T nice -n 19 ionice -c 3 <命令…>

    · .pid 里记的是 timeout 的进程号（exec 不换进程号）
    · timeout 会自己开一个进程组；到点、或者收到 TERM，都会把整组一起结束
      （YABS 拉起来的 fio / Geekbench / iperf3 都在这个组里）
    """
    parts = []
    if (pre.get("has") or {}).get("timeout"):
        parts += ["timeout", "-k", "15", str(int(timeout_sec))]
    if low_priority:
        parts += ["nice", "-n", "19"]
        if pre.get("ionice_ok"):
            parts += ["ionice", "-c", "3"]
    parts += list(argv)
    inner = 'echo $$ > "$1"; shift; exec "$@"'
    return "cd %s && sh -c %s sh %s %s" % (
        shlex.quote(workdir), shlex.quote(inner), shlex.quote(workdir + "/.pid"),
        " ".join(shlex.quote(p) for p in parts))


def _kill_and_clean(client, workdir):
    """杀掉还在跑的本次进程组，删掉测试目录。尽力而为，失败不抛。"""
    if not workdir:
        return False
    try:
        out, _, _ = _run(client, _b64_cmd(KILL_CLEAN_SCRIPT) + " | sh -s -- " + shlex.quote(workdir),
                         timeout=40)
        return "CLEAN_OK" in out
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 基础体检
# ---------------------------------------------------------------------------
def _median(values):
    vals = sorted(v for v in values if v and v < 10000)
    if not vals:
        return None, 0
    mid = len(vals) // 2
    if len(vals) % 2:
        return float(vals[mid]), len(vals)
    return (vals[mid - 1] + vals[mid]) / 2.0, len(vals)


def _build_quick_script(workdir, latency_targets=None, cpu_ok=True, dd_ok=True,
                        bandwidth_targets=None):
    targets = latency_targets or DEFAULT_LATENCY_TARGETS
    # 生成 shell 目标清单：GROUP HOST PORT
    shell_targets = []
    ping_targets = []
    for t in targets:
        g = (t.get("group") or "domestic")[:1].upper()   # domestic→D, intl→I
        shell_targets.append("%s %s %s" % (g, shlex.quote(t["host"]), int(t.get("port") or 443)))
        ping_targets.append("%s %s" % (g, shlex.quote(t["host"])))
    bw = bandwidth_targets if bandwidth_targets is not None else BANDWIDTH_TARGETS
    bw_items = []
    for name, url in bw:
        name = re.sub(r"[^A-Za-z0-9]", "", str(name)) or "target"
        bw_items.append(shlex.quote("%s|%s" % (name, url)))
    return (QUICK_SCRIPT
            .replace("__WORKDIR__", shlex.quote(workdir or ""))
            .replace("__CPU__", "1" if cpu_ok else "0")
            .replace("__DD__", "1" if dd_ok else "0")
            .replace("__TSEC__", str(LATENCY_TIMEOUT))
            .replace("__TMS__", str(LATENCY_TIMEOUT * 1000))
            .replace("__TARGETS__", " ".join('"%s"' % t for t in shell_targets))
            .replace("__PING_TARGETS__", " ".join('"%s"' % t for t in ping_targets))
            .replace("__BW_TARGETS__", " ".join(bw_items)))


def parse_quick_output(out):
    """把基础体检脚本的输出解析成结果片段（raw + 延迟 / 带宽明细）。"""
    kv = _parse_kv(out)
    frag = {
        "raw": {
            "cpu_model": kv.get("CPU_MODEL") or None,
            "cpu_cores": _num(kv.get("CPU_CORES")),
            "cpu_freq_mhz": _num(kv.get("CPU_FREQ_MHZ")),
            "cpu_steal_pct": _num(kv.get("CPU_STEAL_PCT")),
            # 窗口内 steal 占比（当下读数）；采集失败时为 None → 评分退回累计值
            "cpu_steal_window_pct": _num(kv.get("CPU_STEAL_WINDOW_PCT")),
            # 虚拟化类型：steal 只在虚拟化环境才有意义（物理机/容器恒为 0）
            "virt_type": (kv.get("VIRT_TYPE") or "none").strip() or "none",
            "ram_kib": _num(kv.get("MEM_TOTAL_KIB")),
            "ram_available_kib": _num(kv.get("MEM_AVAIL_KIB")),
            "swap_kib": _num(kv.get("SWAP_TOTAL_KIB")),
            "disk_write_mbps": _num(kv.get("DISK_WRITE_MBPS")),
            "disk_read_mbps": _num(kv.get("DISK_READ_MBPS")),
            "net_latency_ms": None,
        },
        "latency_detail": {},
        "ping_detail": {},
        "bandwidth_detail": {},
    }
    raw = frag["raw"]
    for k, v in kv.items():
        # 新格式：LAT_D_<host>_MS / LAT_I_<host>_MS（带组前缀）
        if k.startswith("LAT_") and k.endswith("_MS"):
            mid_part = k[4:-3]
            grp, host = mid_part.split("_", 1) if "_" in mid_part else ("D", mid_part)
            frag["latency_detail"].setdefault(grp, {})[host] = _num(v)
        elif k.startswith("PING_") and k.endswith("_MS"):
            mid_part = k[5:-3]
            grp, host = mid_part.split("_", 1) if "_" in mid_part else ("D", mid_part)
            frag["ping_detail"].setdefault(grp, {})[host] = _num(v)
        elif k.startswith("BANDWIDTH_") and k.endswith("_MBPS"):
            frag["bandwidth_detail"][k[10:-5]] = _num(v)

    # ---- 延迟代表值：按组分别算中位数 ----
    # ⚠️ 为什么分组：延迟目标「就近」不代表线路好。
    #   实测腾讯云首尔那台：到 1.1.1.1 anycast 只要 4ms（在首尔），
    #   但到国内 119.29.29.29 要 41ms。混在一起算中位数会得到「很快」的假象，
    #   而用户（在国内、用户也在国内）真正在意的是**到国内**的延迟。
    #   → 评分用国内组（D）；国际组（I）单独展示，用来判断是否绕路。
    groups = {}
    for grp in set(list(frag["latency_detail"].keys()) + list(frag["ping_detail"].keys())):
        vals = list((frag["latency_detail"].get(grp) or {}).values()) + \
               list((frag["ping_detail"].get(grp) or {}).values())
        med, n = _median(vals)
        groups[grp] = {"median_ms": round(med, 1) if med is not None else None, "samples": n}
    frag["latency_groups"] = groups

    domestic = groups.get("D") or {}
    intl = groups.get("I") or {}
    # 评分取国内组；没有国内组才退回国际组
    if domestic.get("median_ms") is not None:
        raw["net_latency_ms"] = domestic["median_ms"]
        frag["latency_group_used"] = "D"
    elif intl.get("median_ms") is not None:
        raw["net_latency_ms"] = intl["median_ms"]
        frag["latency_group_used"] = "I"
    else:
        frag["latency_group_used"] = None
    frag["latency_samples"] = (domestic.get("samples") or 0) + (intl.get("samples") or 0)

    # 磁盘顺序速度换算成评分引擎认的字段
    if raw.get("disk_write_mbps"):
        raw["disk_seq_write_mbps"] = raw["disk_write_mbps"]
    if raw.get("disk_read_mbps"):
        raw["disk_seq_read_mbps"] = raw["disk_read_mbps"]

    # 带宽：取最快的一个作为该机的代表值
    bw = [v for v in frag["bandwidth_detail"].values() if v]
    if bw:
        raw["net_down_mbps"] = max(bw)

    # CPU 粗测：单核取 3 次的中位数；全核 = N 份同时压完的总吞吐
    nbytes = _num(kv.get("CPU_LIGHT_BYTES"))
    times = sorted(t for t in (_num(kv.get("CPU_LIGHT_T%d" % i)) for i in (1, 2, 3))
                   if t is not None and t > 0.02)
    if nbytes and times:
        single = nbytes / 1e6 / times[len(times) // 2]
        raw["cpu_light_single_mbps"] = round(single, 1)
        n = _num(kv.get("CPU_LIGHT_MULTI_N"))
        tm = _num(kv.get("CPU_LIGHT_MULTI_T"))
        if n and tm and tm > 0.02:
            multi = n * nbytes / 1e6 / tm
            raw["cpu_light_multi_mbps"] = round(multi, 1)
            raw["cpu_light_threads"] = int(n)
            raw["cpu_light_scaling"] = round(multi / single, 2)
    return frag


def _apply_quick(result, frag):
    result.setdefault("raw", {}).update(frag["raw"])
    for k in ("latency_detail", "ping_detail", "bandwidth_detail", "latency_groups",
              "latency_group_used", "latency_samples"):
        result[k] = frag.get(k)


def _run_quick(client, workdir, pre, low_priority, latency_targets, cancel_event, lim,
               notes, bandwidth_targets=None):
    has = pre.get("has") or {}
    cpu_ok = bool(workdir) and has.get("gzip") and has.get("seq")
    if not cpu_ok:
        notes.append("CPU 粗测跳过：%s" % ("没有可写的测试目录" if not workdir else "缺少 gzip / seq"))
    free_mb = _mb(pre.get("work_free_kib"))
    if not workdir:
        dd_ok = False
        notes.append("磁盘 dd 跳过：没有可写的测试目录")
    elif _is_memfs(pre.get("work_fs")):
        dd_ok = False
        notes.append("磁盘 dd 跳过：测试目录在内存盘（%s）上，测不到真实磁盘" % pre.get("work_fs"))
    elif free_mb is not None and free_mb < lim["dd_min_free_mb"]:
        dd_ok = False
        notes.append("磁盘 dd 跳过：测试目录只剩 %d MB" % free_mb)
    else:
        dd_ok = True

    script = _build_quick_script(workdir, latency_targets, cpu_ok=cpu_ok, dd_ok=dd_ok,
                                 bandwidth_targets=bandwidth_targets)
    tmo = SEGMENT_TIMEOUTS["base"]
    if workdir:
        path = workdir + "/quick.sh"
        cmd = "%s > %s && %s" % (_b64_cmd(script), shlex.quote(path),
                                 _runner(workdir, ["bash", path], tmo, low_priority, pre))
    else:
        prefix = ""
        if low_priority:
            prefix = "nice -n 19 " + ("ionice -c 3 " if pre.get("ionice_ok") else "")
        cmd = "%s | %sbash" % (_b64_cmd(script), prefix)
    out, err, rc = _run(client, cmd, timeout=tmo + 90, cancel_event=cancel_event)
    if "BEGIN_QUICK" not in out:
        raise RuntimeError("基础体检脚本没跑起来：%s" % _short(err or out or "无输出"))
    if "END_QUICK" not in out:
        notes.append("基础体检没跑完（%s），后面的项缺测" % ("超时被结束" if rc == 124 else "中途退出"))
    return parse_quick_output(out)


# ---------------------------------------------------------------------------
# YABS
# ---------------------------------------------------------------------------
def _ensure_yabs(client, workdir, cancel_event=None):
    """把 YABS 脚本下载到测试目录（只下一次，三段共用）。返回版本号。"""
    url = shlex.quote(YABS_URL)
    cmd = ("cd %s && { curl -fsSL --max-time 60 %s -o yabs.sh 2>/dev/null"
           " || wget -q -T 60 -O yabs.sh %s 2>/dev/null; }; "
           "grep -m1 '^YABS_VERSION=' yabs.sh 2>/dev/null || echo YABS_MISSING"
           % (shlex.quote(workdir), url, url))
    out, _, _ = _run(client, cmd, timeout=120, cancel_event=cancel_event)
    m = re.search(r'YABS_VERSION="?([^"\s]+)', out)
    if not m:
        raise RuntimeError("下载 YABS 脚本失败（%s 连不上或内容不对）" % YABS_URL)
    return m.group(1)


def _yabs_reason(text):
    """从 YABS 的屏幕输出里挑出「为什么没测」的那几行。"""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text or "")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    hits = [l for l in lines if re.search(
        r"skip|fail|error|not enough|less than|unable|insufficient|add at least|"
        r"can't|cannot|no space|killed|not supported|warning", l, re.I)]
    picked = hits[-2:] if hits else lines[-1:]
    return _short(" / ".join(picked), 200) if picked else ""


def _run_yabs_segment(client, workdir, key, pre, low_priority, cancel_event, need_info):
    flags, part = YABS_SEGMENTS[key]
    flags = list(flags)
    if not need_info:
        flags.append("-n")
    json_path = "%s/r_%s.json" % (workdir, key)
    tmo = SEGMENT_TIMEOUTS[key]
    argv = ["bash", workdir + "/yabs.sh"] + flags + ["-w", json_path]
    out, err, rc = _run(client, _runner(workdir, argv, tmo, low_priority, pre),
                        timeout=tmo + 90, cancel_event=cancel_event)
    jtxt, _, _ = _run(client, "cat %s 2>/dev/null; rm -f %s"
                      % (shlex.quote(json_path), shlex.quote(json_path)), timeout=60)
    data = fix_yabs_json(jtxt)
    if data and data.get(part):
        return data
    if rc == 124:
        raise RuntimeError("超过 %d 分钟没跑完，已强制结束" % (tmo // 60))
    why = _yabs_reason(out + "\n" + err)
    raise RuntimeError("%s%s" % (
        {"fio": "YABS 没给出磁盘结果", "iperf": "YABS 没给出带宽结果",
         "geekbench": "YABS 没给出 Geekbench 结果"}[part],
        ("：" + why) if why else ""))


def _merge_yabs(combined, part_json, part_key):
    """把一段 YABS 的 JSON 并进总结果：系统信息取第一段的，测试数据各取各的。"""
    if combined is None:
        combined = {k: v for k, v in part_json.items() if k not in ("fio", "iperf", "geekbench")}
    elif "ip_info" in part_json and "ip_info" not in combined:
        combined["ip_info"] = part_json["ip_info"]
    combined[part_key] = part_json.get(part_key)
    return combined


# ---------------------------------------------------------------------------
# full 档附加项
# ---------------------------------------------------------------------------
def _collect_full_extra(client, workdir=None, progress_cb=None, cancel_event=None, low_priority=True):
    """full 档附加项：路由（NextTrace）+ IP 质量 + 流媒体解锁。"""
    extra = {"raw": {}, "route": None, "ip_quality": None, "unlock": None}
    prefix = (NICE_PREFIX + " ") if low_priority else ""
    wd = shlex.quote(workdir or "/tmp")

    # --- 路由：优先 NextTrace，回退 besttrace ---
    if progress_cb:
        progress_cb({"phase": "progress", "step": "route", "message": "路由追踪中（NextTrace）"})
    try:
        cmd = ("cd %s && curl -fL -m 60 https://nxtrace.org/nt -o nt.sh 2>/dev/null && "
               "chmod +x nt.sh && %s./nt.sh --tcp 223.5.5.5 2>&1 | head -60; rm -f nt.sh"
               % (wd, prefix))
        out, err, _ = _run(client, cmd, timeout=180, cancel_event=cancel_event)
        hops = []
        for line in out.splitlines():
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
            if m and "AS" in line or (m and "ms" in line):
                hops.append(line.strip()[:160])
        if hops:
            extra["route"] = {"hops": hops[:40]}
            # 粗略识别是否走 CN2（AS4809）
            extra["raw"]["route_cn2"] = 1 if "AS4809" in out else 0
    except BenchCancelled:
        raise
    except Exception:
        pass

    # --- IP 质量 ---
    if progress_cb:
        progress_cb({"phase": "progress", "step": "ip", "message": "IP 质量检测中"})
    try:
        cmd = ("%sbash <(curl -Ls --max-time 90 https://IP.Check.Place) 2>&1 | head -120"
               % prefix)
        out, err, _ = _run(client, cmd, timeout=180, cancel_event=cancel_event)
        if out.strip():
            extra["ip_quality"] = {"raw_text": out[-3000:]}
    except BenchCancelled:
        raise
    except Exception:
        pass

    # --- 流媒体解锁 ---
    if progress_cb:
        progress_cb({"phase": "progress", "step": "unlock", "message": "流媒体解锁检测中"})
    try:
        cmd = ("%sbash <(curl -L -s --max-time 90 https://check.unlock.media) 2>&1 | head -80"
               % prefix)
        out, err, _ = _run(client, cmd, timeout=180, cancel_event=cancel_event)
        if out.strip():
            extra["unlock"] = {"raw_text": out[-2000:]}
    except BenchCancelled:
        raise
    except Exception:
        pass

    return extra


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def _segs_copy(segs):
    return [dict(s) for s in segs]


# ---------------------------------------------------------------------------
# 常驻 AI 助手（OpenClaw / Hermes）：跑之前暂停、跑完恢复，细节见 bench_agents.py
# ---------------------------------------------------------------------------
def _agents_record(pause_agents, profile):
    # pending：True = 动过手、还没确认恢复；False = 查过了，没有停着的；None = 没查清
    #   （面板拿它记台账：中途被关的话，下次启动接着去恢复，见 app.py 的 _agents_ledger_note）
    return {"enabled": bool(pause_agents), "applies": profile in AGENTS.PAUSE_PROFILES, "pending": None,
            "detected": [], "others": [], "paused": [], "resumed": [], "stale_restored": [],
            "mem_before_mb": None, "mem_after_mb": None, "watchdog_min": None,
            "error": None, "resume_error": None, "resume_note": None}


def _agents_prepare(client, result, emit, profile, pause_agents, holder):
    """检测常驻助手；上次没恢复的先恢复；开关开着、档位需要时暂停。

    出错只记进 result["agents"]，不打断跑分。真的动手停之前先把令牌放进 holder，
    这样哪怕停到一半出了异常，收尾时也知道要恢复。
    """
    rec = _agents_record(pause_agents, profile)
    result["agents"] = rec
    emit({"phase": "progress", "step": "agents", "message": "看看有没有常驻的 AI 助手（OpenClaw / Hermes）…"})
    try:
        info = AGENTS.detect(_run, client)
    except Exception as e:
        rec["error"] = "检测常驻助手失败：%s" % _short(e)
        return
    if info.get("stale"):
        # 上次跑分暂停的还没恢复（面板中途被关 / 断网 / 电脑睡眠），先恢复
        try:
            rr = AGENTS.resume(_run, client, None)
            rec["stale_restored"] = [AGENTS.public_item(i) for i in rr["items"]]
            n_ok = sum(1 for i in rr["items"] if i["ok"])
            result["notes"].append("上次跑分暂停的常驻助手还没恢复（面板中途被关或断网了），"
                                   "这次开跑前先恢复了 %d 个" % n_ok)
            info = AGENTS.detect(_run, client)
        except Exception as e:
            # 旧记录还在服务器上：这次别再暂停，否则会把「上次停了哪些」冲掉
            rec["error"] = "恢复上次暂停的常驻助手时出错，这次不再暂停：%s" % _short(e)
            return
    rec["pending"] = False
    targets, others = AGENTS.plan_targets(info)
    rec["detected"] = [AGENTS.public_target(t) for t in targets]
    rec["others"] = others
    if not targets:
        msg = "没发现在跑的 OpenClaw / Hermes"
        if others:
            msg = "检测到 %s 在跑，但没法保证停了能原样拉起来，没动它（原因写在结果里）" % "、".join(
                sorted(set(o["label"] for o in others)))
        emit({"phase": "progress", "step": "agents", "message": msg, "agents": dict(rec)})
        return
    names = "、".join(AGENTS.describe(t) for t in targets)
    if not pause_agents:
        emit({"phase": "progress", "step": "agents",
              "message": "检测到常驻助手：%s。没开「跑之前暂停」，这次不动它们" % names, "agents": dict(rec)})
        return
    if profile not in AGENTS.PAUSE_PROFILES:
        emit({"phase": "progress", "step": "agents",
              "message": "检测到常驻助手：%s。快速体检用不了多少内存，不暂停" % names, "agents": dict(rec)})
        return
    token = AGENTS.new_token()
    deadline = AGENTS.WATCHDOG_SEC.get(profile, 75 * 60)
    holder["token"] = token
    rec["watchdog_min"] = deadline // 60
    rec["pending"] = True                # 先记上再动手：停到一半面板没了也查得到
    emit({"phase": "progress", "step": "agents", "message": "暂停常驻助手：%s…" % names, "agents": dict(rec)})
    try:
        pr = AGENTS.pause(_run, client, targets, token, deadline)
    except Exception as e:
        rec["error"] = "暂停常驻助手时出错：%s" % _short(e)
        return
    if pr.get("abort"):
        holder.pop("token", None)        # 什么都没停，不用恢复
        rec["watchdog_min"] = None
        rec["pending"] = False
        rec["error"] = "没暂停常驻助手：%s" % pr["abort"]
        emit({"phase": "progress", "step": "agents", "message": rec["error"], "agents": dict(rec)})
        return
    # 停之前又查出「停了拉不回来」的，脚本没动它：挪到「只报告」里，写明原因
    mem = {(t["scope"], t["name"]): t.get("rss_kib") for t in targets}
    skipped = [i for i in pr["items"] if i["skip"]]
    holder["skip"] = set((i["scope"], i["name"]) for i in skipped)
    for i in skipped:
        pub = AGENTS.public_item(i)
        rec["others"].append({"kind": pub["kind"], "label": pub["label"],
                              "where": "%s %s" % (pub["where"], pub["name"]), "why": i["skip"],
                              "mem_mb": AGENTS._mb(mem.get((i["scope"], i["name"])))})
    tried = [i for i in pr["items"] if not i["skip"]]
    rec["paused"] = [AGENTS.public_item(i) for i in tried]
    if not pr["done"]:
        rec["error"] = "暂停到一半连接断了，收尾时会重连恢复"
    elif not tried:
        # 一个都没停：把服务器上的暂停记录和保险进程撤掉就行
        rec["watchdog_min"] = None
        try:
            AGENTS.resume(_run, client, token)
            holder.pop("token", None)
            rec["pending"] = False
        except Exception:
            pass                         # 留着 token，收尾时再撤一次
        emit({"phase": "progress", "step": "agents",
              "message": "检测到常驻助手，但停了没法原样拉起来，没动它（原因写在结果里）", "agents": dict(rec)})
        return
    rec["mem_before_mb"] = AGENTS._mb(pr.get("mem_before_kib"))
    rec["mem_after_mb"] = AGENTS._mb(pr.get("mem_after_kib"))
    ok = [i for i in tried if i["ok"]]
    msg = "已暂停 %d 个常驻助手" % len(ok)
    if rec["mem_before_mb"] and rec["mem_after_mb"]:
        msg += "，可用内存 %.1f → %.1f GB" % (rec["mem_before_mb"] / 1024.0, rec["mem_after_mb"] / 1024.0)
    bad = [i for i in tried if not i["ok"]]
    if bad:
        msg += "；%s 没停下来" % "、".join(i["name"] for i in bad)
    emit({"phase": "progress", "step": "agents", "message": msg, "agents": dict(rec)})


def _agents_restore(client, server, connect, result, emit, holder):
    """把这次暂停的常驻助手拉起来。SSH 断了就重连；实在连不上，服务器上的保险会到点恢复。"""
    rec = result.get("agents")
    if rec is None:
        rec = result["agents"] = _agents_record(True, result.get("profile"))
    emit({"phase": "progress", "step": "agents_resume", "message": "恢复常驻助手…"})
    wait_min = rec.get("watchdog_min") or 75
    c, fresh = client, None
    try:
        if not _alive(c):
            fresh = (connect or _ssh_connect)(server)
            c = fresh
        rr = AGENTS.resume(_run, c, holder.get("token"))
    except Exception as e:
        rec["resume_error"] = ("没能恢复（%s）。服务器上的保险会在开跑后 %d 分钟内自动恢复，"
                               "下次跑分开头也会先恢复" % (_short(e), wait_min))
        emit({"phase": "progress", "step": "agents_resume", "message": rec["resume_error"], "agents": dict(rec)})
        return
    finally:
        if fresh is not None:
            try:
                fresh.close()
            except Exception:
                pass
    rec["pending"] = False
    if rr.get("none") or rr.get("other"):
        rec["resume_note"] = "服务器上的暂停记录已经不在了，多半是保险进程到点已经恢复过"
        emit({"phase": "progress", "step": "agents_resume", "message": rec["resume_note"], "agents": dict(rec)})
        return
    items = [i for i in rr["items"] if (i["scope"], i["name"]) not in (holder.get("skip") or ())]
    rec["resumed"] = [AGENTS.public_item(i) for i in items]
    # 停下来之后、恢复之前又在跑了：多半有守护程序 / 定时任务盯着它
    stopped = set((p["scope"], p["name"]) for p in rec["paused"] if p["ok"])
    back = [i["name"] for i in items if i["was_up"] and (i["scope"], i["name"]) in stopped]
    if back:
        rec["resume_note"] = ("%s 在跑分途中自己起来了（可能有守护程序或定时任务盯着它），"
                              "这次的成绩可能受影响" % "、".join(back))
    bad = [i for i in items if not i["ok"]]
    if bad:
        rec["resume_error"] = "%s 没起来（状态：%s），可以手动执行：%s" % (
            "、".join(i["name"] for i in bad),
            "、".join(i["state"] or "未知" for i in bad),
            "；".join(AGENTS.manual_command(i) for i in bad))
        emit({"phase": "progress", "step": "agents_resume", "message": rec["resume_error"], "agents": dict(rec)})
    else:
        emit({"phase": "progress", "step": "agents_resume",
              "message": "常驻助手已恢复：%d 个" % len(items), "agents": dict(rec)})


def _agents_suffix(result):
    """跑分整体失败时，在错误信息后面补一句常驻助手的下落。"""
    rec = result.get("agents") or {}
    if rec.get("resume_error"):
        return "；⚠️ 常驻助手：" + rec["resume_error"]
    if rec.get("resumed"):
        return "（暂停的常驻助手已恢复）"
    return ""


def run_benchmark(server, profile="standard", low_priority=True,
                  progress_cb=None, cancel_event=None, latency_targets=None,
                  checkpoint_cb=None, limits=None, connect=None, bandwidth_targets=None,
                  pause_agents=False):
    """对一台服务器跑分，返回结构化结果。

    流程：连 SSH → 常驻 AI 助手（检测；pause_agents 且标准 / 完整档时暂停）
          → 预检（顺带建测试目录）→ 按预检排段 → 逐段跑 → 杀残留、删测试目录 → 恢复常驻助手。
    暂停放在预检之前：预检看到的就是腾出来之后的内存，原本因内存不够跳过的 Geekbench 能跑上。

    · 每段跑完调一次 checkpoint_cb(result)，调用方拿去存盘 —— 后面哪段出事，前面的成绩都在。
    · 某段失败不影响后面的段；取消则停在当前段。
    · 有任何一段测到了数据就正常返回，result["status"]：
        complete（该跑的都跑完了）/ partial（有段失败）/ cancelled（被取消）
      一段数据都没测到才抛异常（取消抛 BenchCancelled）。

    Returns:
        {"profile", "low_priority", "status", "preflight", "segments", "notes",
         "raw", "yabs", "latency_groups", ..., "collected_at", "elapsed_sec"}
    """
    if profile not in PROFILES:
        raise ValueError("未知 profile: %s" % profile)
    lim = _limits(limits)
    emit = progress_cb or (lambda d: None)
    t_start = time.time()
    result = {
        "profile": profile,
        "low_priority": low_priority,
        "status": "running",
        "started_at": t_start,
        "collected_at": t_start,
        "server_id": server.get("id"),
        "server_name": server.get("name"),
        "raw": {},
        "yabs": None,
        "preflight": None,
        "segments": [],
        "notes": [],
        "agents": None,
    }

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    client = (connect or _ssh_connect)(server)
    workdir = ""
    agents_hold = {}       # 真的暂停了常驻助手才有 token，收尾时据此恢复
    fatal = None
    try:
        # 不传 cancel_event：停到一半被打断，远端还在停、本地又去恢复，会乱
        try:
            _agents_prepare(client, result, emit, profile, pause_agents, agents_hold)
        except Exception as e:          # 这一步出任何意外都不打断跑分
            rec = result.get("agents") or _agents_record(pause_agents, profile)
            rec["error"] = "常驻助手这一步出错：%s" % _short(e)
            result["agents"] = rec
        if cancelled():
            raise BenchCancelled("已取消")
        emit({"phase": "progress", "step": "preflight", "message": "预检：看可用内存、磁盘空间和工具…"})
        pre = _preflight(client, cancel_event)
        workdir = pre.get("work_dir") or ""
        result["preflight"] = public_preflight(pre)
        segs = plan_segments(profile, low_priority, pre, lim)
        result["segments"] = segs
        todo = [s for s in segs if s["status"] == "pending"]
        emit({"phase": "progress", "step": "plan",
              "message": "预检完成：要跑 %d 项%s" % (
                  len(todo), "，跳过 %d 项" % (len(segs) - len(todo)) if len(segs) > len(todo) else ""),
              "segments": _segs_copy(segs), "preflight": result["preflight"]})

        yabs_error = None
        for i, seg in enumerate(todo):
            if cancelled():
                break
            key = seg["key"]
            seg["status"] = "running"
            emit({"phase": "progress", "step": key,
                  "message": "（%d/%d）%s…" % (i + 1, len(todo), seg["label"]),
                  "segments": _segs_copy(segs)})
            t0 = time.time()
            try:
                if key == "base":
                    frag = _run_quick(client, workdir, pre, low_priority, latency_targets,
                                      cancel_event, lim, result["notes"], bandwidth_targets)
                    _apply_quick(result, frag)
                elif key in YABS_SEGMENTS:
                    if yabs_error:
                        raise RuntimeError(yabs_error)
                    if not result.get("yabs_version"):
                        try:
                            result["yabs_version"] = _ensure_yabs(client, workdir, cancel_event)
                        except BenchCancelled:
                            raise
                        except Exception as e:
                            yabs_error = _short(e)
                            raise
                    part = _run_yabs_segment(client, workdir, key, pre, low_priority, cancel_event,
                                             need_info=result.get("yabs") is None)
                    result["yabs"] = _merge_yabs(result.get("yabs"), part, YABS_SEGMENTS[key][1])
                elif key == "extra":
                    extra = _collect_full_extra(client, workdir, progress_cb=progress_cb,
                                                cancel_event=cancel_event, low_priority=low_priority)
                    result["extra"] = extra
                    result["raw"].update(extra.get("raw") or {})
                seg["status"] = "ok"
                seg["reason"] = None
            except BenchCancelled:
                seg["status"] = "cancelled"
                seg["reason"] = "已取消"
            except Exception as e:
                seg["status"] = "failed"
                seg["reason"] = _short(e)
            seg["elapsed_sec"] = round(time.time() - t0, 1)
            if seg["status"] == "cancelled":
                break
            if seg["status"] == "failed" and not _alive(client):
                for s in todo[i + 1:]:
                    s["status"] = "failed"
                    s["reason"] = "SSH 连接断了，没跑"
                break
            if checkpoint_cb and any(s["status"] == "ok" for s in segs):
                result["collected_at"] = time.time()
                result["elapsed_sec"] = round(time.time() - t_start, 1)
                checkpoint_cb(result)
            emit({"phase": "progress", "step": key,
                  "message": "%s：%s" % (seg["label"], "完成" if seg["status"] == "ok" else "失败"),
                  "segments": _segs_copy(segs)})
    except BenchCancelled:
        pass
    except Exception as e:
        fatal = e
    finally:
        if workdir:
            emit({"phase": "progress", "step": "cleanup", "message": "清理远端测试目录…"})
            _kill_and_clean(client, workdir)
        if agents_hold.get("token"):
            # 跑分进程都清掉了，内存腾回来了，再把助手拉起来
            try:
                _agents_restore(client, server, connect, result, emit, agents_hold)
            except Exception as e:
                rec = result.get("agents") or _agents_record(True, profile)
                rec["resume_error"] = "恢复时出了意外（%s）。服务器上的保险会到点自动恢复" % _short(e)
                result["agents"] = rec
        try:
            client.close()
        except Exception:
            pass

    if fatal is not None:
        suffix = _agents_suffix(result)
        if suffix:
            raise RuntimeError(_short(fatal, 400) + suffix) from fatal
        raise fatal

    for s in result["segments"]:
        if s["status"] in ("pending", "running"):
            s["status"] = "cancelled" if cancelled() else "failed"
            s["reason"] = "已取消，没跑" if cancelled() else (s.get("reason") or "没跑")
    states = [s["status"] for s in result["segments"]]
    if "ok" not in states:
        if cancelled():
            raise BenchCancelled("已取消，还没测到数据" + _agents_suffix(result))
        why = next((s.get("reason") for s in result["segments"] if s.get("reason")), None)
        raise RuntimeError((why or "没有测到任何数据") + _agents_suffix(result))
    if cancelled() or "cancelled" in states:
        result["status"] = "cancelled"
    elif "failed" in states:
        result["status"] = "partial"
    else:
        result["status"] = "complete"
    result["collected_at"] = time.time()
    result["elapsed_sec"] = round(time.time() - t_start, 1)
    return result


# ---------------------------------------------------------------------------
# 多次跑分合并（跑分评估页 / 首页徽章用）
# ---------------------------------------------------------------------------
# raw 里的字段按「同一次测出来的」分组，组内一起取，免得拼出不同时间的半截数据
_RAW_GROUPS = (
    ("sysinfo", ("cpu_model", "cpu_cores", "cpu_freq_mhz", "virt_type",
                 "ram_kib", "ram_available_kib", "swap_kib")),
    ("steal", ("cpu_steal_pct", "cpu_steal_window_pct")),
    ("cpu_light", ("cpu_light_single_mbps", "cpu_light_multi_mbps",
                   "cpu_light_threads", "cpu_light_scaling")),
    ("disk_quick", ("disk_write_mbps", "disk_read_mbps",
                    "disk_seq_write_mbps", "disk_seq_read_mbps")),
    ("net_down", ("net_down_mbps",)),
    ("latency", ("net_latency_ms",)),
)


def merge_runs(results):
    """把同一台机器的多次跑分（新的在前）合成一份「每项取最近一次真测到的值」。

    为什么：quick 不跑 Geekbench、低优先级的 standard 不跑 iperf3、
    小内存机的 standard 会跳过 Geekbench…… 如果只看最近一次，
    跑一次 quick 就会把上周 standard 测到的 Geekbench / fio 盖掉，
    跑分评估页和下游（比如 My VPS）就会在「实测」和「估算」之间来回跳。

    规则：YABS 的 fio / iperf / geekbench 三块、以及基础体检的各组数据，
    各自取最近一次有这块数据的那次跑分。评分时 Geekbench 优先于 CPU 粗测、
    fio 优先于 dd（bench_score 本来就这么取）。

    返回结构和单次跑分一样（可以直接拿去评分），另带：
      sources:      {"geekbench"|"fio"|"iperf"|"sysinfo"|...: {"collected_at", "profile"}}
      dim_sources:  {"cpu"|"disk"|...: [{"what", "collected_at", "profile"}, ...]}
    """
    results = [r for r in (results or []) if isinstance(r, dict)]
    if not results:
        return None

    def src(r):
        return {"collected_at": r.get("collected_at"), "profile": r.get("profile")}

    sources = {}
    yabs = {}
    for part in ("geekbench", "fio", "iperf"):
        for r in results:
            y = r.get("yabs") or {}
            if y.get(part):
                yabs[part] = y[part]
                sources[part] = src(r)
                break
    for r in results:
        y = r.get("yabs") or {}
        if y:
            for k in ("version", "os", "net", "cpu", "mem", "ip_info"):
                if k in y:
                    yabs[k] = y[k]
            sources["yabs_info"] = src(r)
            break

    raw = {}
    latency_groups = None
    for group, keys in _RAW_GROUPS:
        for r in results:
            rr = r.get("raw") or {}
            if any(rr.get(k) is not None for k in keys):
                for k in keys:
                    if rr.get(k) is not None:
                        raw[k] = rr[k]
                sources[group] = src(r)
                if group == "latency":
                    latency_groups = r.get("latency_groups")
                break
    # 只跑过老版 standard 的机器 raw 是空的，型号 / 核数从 YABS 里补
    ycpu = yabs.get("cpu") or {}
    if raw.get("cpu_model") is None and ycpu.get("model"):
        raw["cpu_model"] = ycpu.get("model")
    if raw.get("cpu_cores") is None and ycpu.get("cores") is not None:
        raw["cpu_cores"] = ycpu.get("cores")
    if raw.get("cpu_freq_mhz") is None and ycpu.get("freq"):
        try:
            raw["cpu_freq_mhz"] = float(str(ycpu["freq"]).split()[0])
        except (ValueError, IndexError):
            pass
    if raw.get("ram_kib") is None and (yabs.get("mem") or {}).get("ram"):
        raw["ram_kib"] = yabs["mem"]["ram"]

    labels = {
        "geekbench": "Geekbench 6", "cpu_light": "CPU 粗测", "fio": "fio",
        "disk_quick": "dd", "iperf": "iperf3 带宽", "net_down": "下载测速",
        "latency": "延迟", "sysinfo": "内存容量", "yabs_info": "内存容量", "steal": "抢占率",
    }

    def pick(*names):
        out = []
        for n in names:
            if n in sources:
                d = dict(sources[n])
                d["what"] = labels.get(n, n)
                out.append(d)
        return out

    dim_sources = {
        "cpu": pick("geekbench") or pick("cpu_light"),
        "disk": pick("fio") or pick("disk_quick"),
        "network": pick("iperf", "latency") if "iperf" in sources else pick("net_down", "latency"),
        "memory": pick("sysinfo") or pick("yabs_info"),
        "stability": pick("steal"),
    }
    newest = results[0]
    return {
        "profile": newest.get("profile"),
        "low_priority": newest.get("low_priority"),
        "status": newest.get("status") or "complete",
        "collected_at": newest.get("collected_at"),
        "raw": raw,
        "yabs": yabs or None,
        "latency_groups": latency_groups,
        "sources": sources,
        "dim_sources": dim_sources,
        "runs": len(results),
    }


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def bench_dir(data_dir):
    return os.path.join(str(data_dir), "benchmarks")


def save_result(data_dir, server_id, result, path=None):
    """保存跑分结果，返回文件路径。

    传 path 就原地覆盖 —— 分段跑每段结束都存一次，始终是同一个文件。
    """
    import pathlib
    if path:
        p = pathlib.Path(path)
    else:
        root = pathlib.Path(bench_dir(data_dir))
        root.mkdir(parents=True, exist_ok=True)
        # 带毫秒：同一秒里跑两次（比如测试、或者 quick 秒失败后马上重跑）不能互相覆盖。
        # 文件名按字典序倒排就是新的在前（list_results 靠这个排序）
        now = time.time()
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-%03d" % int((now % 1) * 1000)
        p = root / ("%s_%s.json" % (server_id, ts))
        while p.exists():
            now += 0.001
            ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-%03d" % int((now % 1) * 1000)
            p = root / ("%s_%s.json" % (server_id, ts))
    payload = {k: v for k, v in dict(result).items() if not str(k).startswith("_")}
    payload["saved_at"] = time.time()
    tmp = str(p) + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, str(p))
    return str(p)


def list_results(data_dir, server_id=None, limit=50):
    """列出历史跑分记录（新的在前）。每条带 `_file`（文件名，不落盘）。"""
    import pathlib
    root = pathlib.Path(bench_dir(data_dir))
    if not root.exists():
        return []
    out = []
    for p in sorted(root.glob("*.json"), reverse=True):
        if server_id and not p.name.startswith(str(server_id) + "_"):
            continue
        try:
            with io.open(str(p), encoding="utf-8") as fh:
                d = json.load(fh)
        except (ValueError, OSError):
            continue
        if isinstance(d, dict):
            d["_file"] = p.name
            out.append(d)
        if len(out) >= limit:
            break
    return out


def load_result(data_dir, filename):
    import pathlib
    p = pathlib.Path(bench_dir(data_dir)) / filename
    if not p.exists():
        return None
    with io.open(str(p), encoding="utf-8") as fh:
        return json.load(fh)
