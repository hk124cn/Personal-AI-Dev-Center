# -*- coding: utf-8 -*-
"""「跑分前暂停常驻 AI 助手」的**真 Linux** 端到端验证（本机 WSL，wsl.exe 冒充 SSH）。

验证 backend/bench_agents.py 里三段远端脚本（检测 / 暂停 / 恢复）在真 systemd 上的行为：
  · root：系统服务、其他账号的用户服务都能认出来、停掉、拉起来；名字看不出来但 ExecStart 是网关的也算；
    不是网关的 hermes 服务不误伤；nohup 起的进程只报告不动；看日志的 tail 不算
  · 普通账号：只能停自己的用户服务，系统服务只报告
  · Restart=always 的服务 stop 后不会被 systemd 拉回来
  · 停了拉不回来的不停：systemd-run 起的临时服务、有别的在跑的服务依赖它
  · 保险进程到点自己恢复；正常恢复会撤掉保险进程、删掉服务器上的两个文件
  · 令牌对不上不恢复；any 能恢复上次留下的；旧记录还在时不会再暂停一次
  · 停到一半断网、面板重连回来恢复：两边撞车，最后全都在跑
  · 起来几秒后又崩的：如实报告没起来；跑分途中自己起来过的：看得出来
  · Docker（本机有 Docker Desktop 和 python 镜像才测，不下载镜像）：停 / 起普通容器，不碰 --rm 和编排管着的
  · run_benchmark(standard, pause_agents=True) 整条流程：先停、跑完再起，结果里不带账号名
  · quick 只检测不暂停

测试夹具名字都带 devctest，结束时全部删掉：
  /opt/devctest/                               假助手（占几十 MB 内存后睡觉）
  /etc/systemd/system/*devctest*.service       假服务（每种情况一个）
  ~/.config/systemd/user/hermes-gateway-devctest.service  假 Hermes（普通账号的用户服务）
  nohup 起的假 OpenClaw 进程、tail 一个日志文件     （都不该被停）
  /usr/local/bin/docker                        转给 Windows 的 docker.exe（原来就有这个文件则跳过 Docker 部分）
  容器 openclaw-devctest / openclaw-rm-devctest / hermes-agent-managed-devctest
测试期间会临时给普通账号开 linger（用户服务不随会话结束），原来没开的结束时关回去。

不碰任何真实服务器、不访问外网。WSL 里如果本来就有真的 OpenClaw / Hermes，整合测试那一段会跳过，
免得把它们也停了。

用法：
    backend/build_venv/Scripts/python.exe tools/bench_agents_wsl_e2e.py
不在 run_checks 里（依赖 WSL + systemd，要跑两三分钟）。
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from backend import bench as B  # noqa: E402
from backend import bench_agents as A  # noqa: E402
import bench_wsl_e2e as W  # noqa: E402

DISTRO = W.DISTRO
check = W.check

FAKE_AGENT = r'''import sys, time
mb = int(sys.argv[-1]) if sys.argv[-1].isdigit() else 50
b = bytearray(b"x" * (mb << 20))
time.sleep(10 ** 7)
'''

SYS_UNIT = "openclaw-gateway-devctest.service"
RELAY_UNIT = "hermes-devctest-relay.service"          # 名字带 hermes 但不是网关
USER_UNIT = "hermes-gateway-devctest.service"
CUSTOM_UNIT = "qqbot-devctest.service"                # 名字看不出来，ExecStart 是 openclaw gateway
NEEDED_UNIT = "openclaw-needed-devctest.service"      # 有别的服务 Requires= 它
DEPENDENT_UNIT = "tunnel-devctest.service"
TRANSIENT_UNIT = "openclaw-transient-devctest.service"  # systemd-run 起的
CRASH_UNIT = "openclaw-crash-devctest.service"        # 有 /opt/devctest/boom 时一起来就崩
SLOW_UNIT = "openclaw-slow-devctest.service"          # 停一次要 6 秒
EXTRA_UNITS = (CUSTOM_UNIT, NEEDED_UNIT, DEPENDENT_UNIT, CRASH_UNIT, SLOW_UNIT)

AGENT = "/usr/bin/python3 /opt/devctest/fakeagent.py"
UNIT_TPL = "[Unit]\nDescription=DevCenter bench test\n%s[Service]\nExecStart=%s\nRestart=always\nRestartSec=%s\n%s"


def wsl_root(cmd, timeout=120):
    b = base64.b64encode(cmd.encode()).decode()
    r = subprocess.run(["wsl.exe", "-d", DISTRO, "-u", "root", "--", "bash", "-c", "echo %s|base64 -d|bash" % b],
                       capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", "replace").replace("\r", "")


class RootClient(W.WSLClient):
    def exec_command(self, cmd, timeout=None):
        self.cmds.append(cmd)
        wrapped = ("f=$(mktemp /tmp/.fakessh.XXXXXX); echo %s|base64 -d>\"$f\"; bash \"$f\"; rc=$?; "
                   "rm -f \"$f\"; exit $rc" % base64.b64encode(cmd.encode()).decode())
        outer = "echo %s|base64 -d|bash" % base64.b64encode(wrapped.encode()).decode()
        p = subprocess.Popen(["wsl.exe", "-d", DISTRO, "-u", "root", "--", "bash", "-c", outer],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ch = W.Chan(p)
        return W._Std(ch), W._Std(ch), W._Std(ch)


def sys_state(unit):
    return wsl_root("systemctl is-active %s" % unit).strip()


def user_state(unit):
    return W.wsl("systemctl --user is-active %s" % unit).strip()


def watchdogs():
    return wsl_root("pgrep -f devcenter_agents_resume | wc -l").strip()


def state_files(home):
    return wsl_root("ls %s/.devcenter_agents_paused %s/.devcenter_agents_resume.sh 2>/dev/null | wc -l"
                    % (home, home)).strip()


def put_unit(name, body):
    return "echo %s | base64 -d > /etc/systemd/system/%s\n" % (base64.b64encode(body.encode()).decode(), name)


def setup(uname, uhome):
    tmp = tempfile.mkdtemp(prefix="agents_wsl_")
    p = os.path.join(tmp, "fakeagent.py")
    with open(p, "w", newline="\n") as fh:
        fh.write(FAKE_AGENT)
    src = W.to_wsl_path(p)
    user_unit = UNIT_TPL % ("", AGENT + " hermes gateway 60", "1", "")
    linger_before = wsl_root("test -f /var/lib/systemd/linger/%s && echo yes || echo no" % uname).strip()
    out = wsl_root("set -e\nmkdir -p /opt/devctest\ncp '%s' /opt/devctest/fakeagent.py\n"
                   "echo log > /opt/devctest/openclaw-gateway.log\nchmod 755 /opt/devctest\n"
                   "chmod 644 /opt/devctest/*\n" % src
                   + put_unit(SYS_UNIT, UNIT_TPL % ("", AGENT + " openclaw gateway 80", "1", ""))
                   + put_unit(RELAY_UNIT, UNIT_TPL % ("", "/bin/sleep 100000", "1", ""))
                   + "systemctl daemon-reload\nsystemctl start %s %s\nloginctl enable-linger %s\necho SETUP_ROOT_OK\n"
                   % (SYS_UNIT, RELAY_UNIT, uname))
    shutil.rmtree(tmp, ignore_errors=True)
    # 最后 sleep 1：会话结束得太快，后台进程还没来得及 setsid 脱离就一起没了
    out2 = W.wsl("""
mkdir -p ~/.config/systemd/user
echo %s | base64 -d > ~/.config/systemd/user/%s
systemctl --user daemon-reload
systemctl --user start %s
setsid nohup python3 /opt/devctest/fakeagent.py openclaw gateway 10 >/dev/null 2>&1 < /dev/null &
setsid nohup tail -f /opt/devctest/openclaw-gateway.log >/dev/null 2>&1 < /dev/null &
sleep 1
echo SETUP_USER_OK
""" % (base64.b64encode(user_unit.encode()).decode(), USER_UNIT, USER_UNIT))
    time.sleep(3)
    return ("SETUP_ROOT_OK" in out and "SETUP_USER_OK" in out2), linger_before, out + out2


def setup_extra():
    """第二批夹具：各种「停了拉不回来 / 撞车 / 起来就崩」。"""
    crash = ("/bin/sh -c 'if [ -e /opt/devctest/boom ]; then exit 1; fi; exec %s openclaw gateway 10'" % AGENT)
    out = wsl_root("set -e\n"
                   + put_unit(CUSTOM_UNIT, UNIT_TPL % ("", AGENT + " openclaw gateway 20", "1", ""))
                   + put_unit(NEEDED_UNIT, UNIT_TPL % ("", AGENT + " openclaw gateway 10", "1", ""))
                   + put_unit(DEPENDENT_UNIT, UNIT_TPL % ("Requires=%s\nAfter=%s\n" % (NEEDED_UNIT, NEEDED_UNIT),
                                                          "/bin/sleep 100000", "1", ""))
                   + put_unit(CRASH_UNIT, UNIT_TPL % ("", crash, "30", ""))
                   + put_unit(SLOW_UNIT, UNIT_TPL % ("", AGENT + " openclaw gateway 10", "1",
                                                     "ExecStop=/bin/sleep 6\n"))
                   + "systemctl daemon-reload\nsystemctl start %s\n" % " ".join(EXTRA_UNITS)
                   + "systemd-run --unit=%s --collect %s openclaw gateway 10\necho EXTRA_OK\n" % (TRANSIENT_UNIT, AGENT))
    time.sleep(2)
    return "EXTRA_OK" in out


def cleanup(uname, uhome, linger_before):
    W.wsl("systemctl --user stop %s; rm -f ~/.config/systemd/user/%s; systemctl --user daemon-reload; "
          "rm -f ~/.devcenter_agents_paused ~/.devcenter_agents_resume.sh" % (USER_UNIT, USER_UNIT))
    units = " ".join((SYS_UNIT, RELAY_UNIT, TRANSIENT_UNIT) + EXTRA_UNITS)
    wsl_root("pkill -f devcenter_agents_resume; systemctl stop %s; systemctl reset-failed %s; "
             "rm -f /etc/systemd/system/*devctest*.service; systemctl daemon-reload; "
             "pkill -f /opt/devctest/; rm -rf /opt/devctest; "
             "rm -f /root/.devcenter_agents_paused /root/.devcenter_agents_resume.sh" % (units, units))
    if linger_before != "yes":
        wsl_root("loginctl disable-linger %s" % uname)


def mem_free_total():
    """可用内存 + 内核留在每个 CPU 缓存页里的（KiB）。WSL 的新内核会先把释放的页攒在那里，不算进可用。"""
    return int(wsl_root("a=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo); "
                        "p=$(awk '/^ +count:/{s+=$2} END{print s*4}' /proc/zoneinfo); echo $((a + p))").strip() or 0)


# ---------------------------------------------------------------------------
# Docker 部分：WSL 里的 docker 命令转给 Windows 的 docker.exe（真的 Docker Desktop）
# ---------------------------------------------------------------------------
DOCKER_IMAGE = "python:3.12-slim"
CTR_OK, CTR_RM, CTR_MANAGED = "openclaw-devctest", "openclaw-rm-devctest", "hermes-agent-managed-devctest"


def dkr(*args, **kw):
    try:
        r = subprocess.run(["docker"] + list(args), capture_output=True, timeout=kw.get("timeout", 60))
        return r.returncode, r.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def docker_section():
    exe = shutil.which("docker.exe") or shutil.which("docker")
    if not exe or dkr("version", "--format", "{{.Server.Version}}")[0] != 0:
        print("跳过 Docker 部分：本机 Docker 没开")
        return
    if not dkr("images", "-q", DOCKER_IMAGE)[1]:
        print("跳过 Docker 部分：本机没有 %s 镜像（不去下载）" % DOCKER_IMAGE)
        return
    if wsl_root("test -e /usr/local/bin/docker && echo yes").strip() == "yes":
        print("跳过 Docker 部分：WSL 里本来就有 /usr/local/bin/docker")
        return
    before = sorted(dkr("ps", "-q", "--no-trunc")[1].split())
    sleeper = "b=bytearray(b'x'*(30<<20)); import time; time.sleep(10**7)"
    try:
        wsl_root("printf '#!/bin/sh\\nexec \"%s\" \"$@\"\\n' > /usr/local/bin/docker; chmod 755 /usr/local/bin/docker"
                 % W.to_wsl_path(exe if exe.lower().endswith(".exe") else exe + ".exe"))
        base = ("run", "-d", "--pull=never")
        ok = all(dkr(*(base + extra + (DOCKER_IMAGE, "python", "-c", sleeper)))[0] == 0 for extra in (
            ("--name", CTR_OK, "--restart", "always"),
            ("--name", CTR_RM, "--rm"),
            ("--name", CTR_MANAGED, "--label", "com.docker.swarm.task.id=devctest")))
        check("Docker：测试容器建好了", ok)
        if not ok:
            return
        rc = RootClient()
        info = A.detect(B._run, rc)
        check("Docker：能用", info["docker"] == "ok", info["docker"])
        flags = {c["name"]: (c["kind"], c["flag"]) for c in info["containers"] if c["kind"]}
        check("Docker：三个容器都认出来了，标记也对", flags == {
            CTR_OK: ("openclaw", ""), CTR_RM: ("openclaw", "rm"), CTR_MANAGED: ("hermes", "managed")}, flags)
        info["units"], info["procs"] = [], []           # 只看容器
        targets, others = A.plan_targets(info)
        check("Docker：只停普通容器", [t["name"] for t in targets] == [CTR_OK], targets)
        check("Docker：--rm 和编排管着的写明原因", sorted(o["why"][:5] for o in others) ==
              sorted(("起的时候带", "由 Swa")), [o["why"] for o in others])
        tok = A.new_token()
        pr = A.pause(B._run, rc, targets, tok, 600)
        check("Docker：停了（--restart=always 也没自己起来）",
              [(i["name"], i["ok"]) for i in pr["items"]] == [(CTR_OK, True)]
              and dkr("inspect", "-f", "{{.State.Status}}", CTR_OK)[1] == "exited", pr["items"])
        check("Docker：另外两个没被动", all(dkr("inspect", "-f", "{{.State.Status}}", n)[1] == "running"
                                    for n in (CTR_RM, CTR_MANAGED)))
        rr = A.resume(B._run, rc, tok)
        check("Docker：起来了", [(i["name"], i["ok"], i["was_up"]) for i in rr["items"]] == [(CTR_OK, True, False)]
              and dkr("inspect", "-f", "{{.State.Status}}", CTR_OK)[1] == "running", rr["items"])
        check("Docker：重启策略没变", dkr("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", CTR_OK)[1] == "always")
    finally:
        dkr("rm", "-f", CTR_OK, CTR_RM, CTR_MANAGED)
        wsl_root("rm -f /usr/local/bin/docker")
        after = sorted(dkr("ps", "-q", "--no-trunc")[1].split())
        check("Docker：测试容器删干净了，别的容器原样在跑", after == before, (len(before), len(after)))


def main():
    if not shutil.which("wsl.exe") or "ok" not in W.wsl("echo ok", timeout=60):
        print("跳过：没有 WSL 发行版 %s" % DISTRO)
        return 0
    if wsl_root("ps -p 1 -o comm=").strip() != "systemd":
        print("跳过：WSL 里没开 systemd（/etc/wsl.conf 的 [boot] systemd=true）")
        return 0
    if "python3" not in wsl_root("command -v python3"):
        print("跳过：WSL 里没有 python3")
        return 0
    uname = W.wsl("id -un").strip()
    uhome = W.wsl("echo $HOME").strip()
    leftover = wsl_root("ls /etc/systemd/system/*devctest* 2>/dev/null | wc -l").strip()
    if leftover != "0":
        print("上次的测试夹具还在，先清掉")
        cleanup(uname, uhome, "yes")
    ok, linger_before, log = setup(uname, uhome)
    check("测试夹具建好了", ok, log[-300:])
    try:
        if not ok:
            return 1
        check("假服务都在跑", sys_state(SYS_UNIT) == "active" and sys_state(RELAY_UNIT) == "active"
              and user_state(USER_UNIT) == "active",
              (sys_state(SYS_UNIT), sys_state(RELAY_UNIT), user_state(USER_UNIT)))
        rc = RootClient()

        # ---------- 1. root 检测 ----------
        info = A.detect(B._run, rc)
        targets, others = A.plan_targets(info)
        names = [(t["scope"], t["name"]) for t in targets]
        check("root：PRIV=root", info["priv"] == "root", info["priv"])
        check("root：认出系统服务（假 OpenClaw）", ("system", SYS_UNIT) in names, names)
        check("root：认出普通账号的用户服务（假 Hermes，user-other）", ("user-other", USER_UNIT) in names, names)
        check("root：不是网关的 hermes 服务没被认成 Hermes",
              not any(RELAY_UNIT in n for _, n in names) and not any(RELAY_UNIT in o["where"] for o in others),
              (names, others))
        plain = [o for o in others if o["where"] == "普通进程" and o["kind"] == "openclaw"]
        check("root：nohup 起的进程只报告不动", len(plain) == 1, others)
        check("root：tail 日志的不算（内存数只有假助手自己的）", plain and 10 <= (plain[0]["mem_mb"] or 0) <= 30, plain)
        mine = [t for t in targets if "devctest" in t["name"]]
        mem = {t["name"]: t["rss_kib"] // 1024 for t in mine}
        check("root：内存数对得上（80 / 60 MB 左右）",
              70 <= mem.get(SYS_UNIT, 0) <= 120 and 50 <= mem.get(USER_UNIT, 0) <= 100, mem)
        real = [t for t in targets if "devctest" not in t["name"]]

        # ---------- 2. 暂停 → 恢复 ----------
        tok = A.new_token()
        total0 = mem_free_total()
        pr = A.pause(B._run, rc, mine, tok, 600)
        check("暂停：两个都停了", len(pr["items"]) == 2 and all(i["ok"] for i in pr["items"]), pr["items"])
        freed = (pr["mem_after_kib"] or 0) - (pr["mem_before_kib"] or 0)
        total = mem_free_total() - total0
        check("暂停：真的腾出了 100 MB 以上（算上内核缓存页）", total > 100 * 1024, total // 1024)
        check("暂停：脚本报的可用内存是涨的", freed > 10 * 1024, freed // 1024)
        time.sleep(3)
        check("Restart=always 没把系统服务拉回来", sys_state(SYS_UNIT) == "inactive", sys_state(SYS_UNIT))
        check("用户服务也停着", user_state(USER_UNIT) == "inactive", user_state(USER_UNIT))
        check("不是网关的那个没被动", sys_state(RELAY_UNIT) == "active")
        check("服务器上有暂停记录和恢复脚本", state_files("/root") == "2", state_files("/root"))
        check("保险进程在", watchdogs() == "1", watchdogs())
        info2 = A.detect(B._run, rc)
        check("再检测能看到暂停记录", (info2["stale"] or {}).get("token") == tok, info2["stale"])
        rr = A.resume(B._run, rc, tok)
        check("恢复：两个都起来了", len(rr["items"]) == 2 and all(i["ok"] for i in rr["items"]), rr["items"])
        check("恢复：撤掉了保险进程", rr["watchdog_stopped"] and watchdogs() == "0", watchdogs())
        check("恢复：服务器上的两个文件都删了", state_files("/root") == "0")
        time.sleep(2)
        check("恢复后真的在跑", sys_state(SYS_UNIT) == "active" and user_state(USER_UNIT) == "active")

        # ---------- 3. 保险到点自己恢复 ----------
        tok = A.new_token()
        script = A.build_pause_script(mine, tok, 60).replace("sleep 60;", "sleep 4;")
        out, _, _ = B._run(rc, A._b64_cmd(script) + " | sh", timeout=300)
        pr = A.parse_pause(out)
        check("（保险）暂停成功", all(i["ok"] for i in pr["items"]) and pr["watchdog"], pr["items"])
        time.sleep(12)
        check("（保险）到点自己把系统服务拉起来了", sys_state(SYS_UNIT) == "active", sys_state(SYS_UNIT))
        check("（保险）用户服务也起来了", user_state(USER_UNIT) == "active", user_state(USER_UNIT))
        check("（保险）文件都删了、保险进程退出了", state_files("/root") == "0" and watchdogs() == "0",
              (state_files("/root"), watchdogs()))

        # ---------- 4. 令牌对不上不恢复；any 恢复上次留下的 ----------
        tok = A.new_token()
        A.pause(B._run, rc, mine, tok, 600)
        rr = A.resume(B._run, rc, "ffffffffffffffff")
        check("令牌对不上：不恢复", rr["other"] and sys_state(SYS_UNIT) == "inactive")
        pr = A.pause(B._run, rc, mine, A.new_token(), 600)
        check("旧记录还在：不会再暂停一次、旧记录没被冲掉", pr["abort"] and not pr["items"]
              and wsl_root("grep -c %s /root/.devcenter_agents_paused" % tok).strip() == "1", pr)
        rr = A.resume(B._run, rc, None)
        check("any：恢复上次留下的", len(rr["items"]) == 2 and all(i["ok"] for i in rr["items"]), rr["items"])
        check("any：保险进程也撤了", watchdogs() == "0", watchdogs())

        # ---------- 4b. 停了拉不回来的 / 撞车 / 起来就崩 ----------
        check("第二批夹具建好了", setup_extra())
        info = A.detect(B._run, rc)
        targets, others = A.plan_targets(info)
        names = [t["name"] for t in targets]
        check("名字看不出来、ExecStart 是网关的也认出来", CUSTOM_UNIT in names, names)
        check("依赖它的那个服务本身不算", DEPENDENT_UNIT not in names, names)

        def pick(*want):
            return [t for t in targets if t["name"] in want]

        tok = A.new_token()
        pr = A.pause(B._run, rc, pick(CUSTOM_UNIT, NEEDED_UNIT, TRANSIENT_UNIT), tok, 600)
        st = {i["name"]: i for i in pr["items"]}
        check("自定义名字的停了", st[CUSTOM_UNIT]["ok"], st.get(CUSTOM_UNIT))
        check("有服务依赖它的没停，说明了是谁", DEPENDENT_UNIT in st[NEEDED_UNIT]["skip"]
              and sys_state(NEEDED_UNIT) == "active" and sys_state(DEPENDENT_UNIT) == "active", st.get(NEEDED_UNIT))
        check("systemd-run 起的临时服务没停", "临时服务" in st[TRANSIENT_UNIT]["skip"]
              and sys_state(TRANSIENT_UNIT) == "active", st.get(TRANSIENT_UNIT))
        wsl_root("systemctl start %s" % CUSTOM_UNIT)         # 假装跑分途中被守护程序拉起来
        rr = A.resume(B._run, rc, tok)
        rs = {i["name"]: i for i in rr["items"]}
        check("恢复：三个都在跑；看得出自定义那个中途自己起来过", all(i["ok"] for i in rr["items"])
              and rs[CUSTOM_UNIT]["was_up"], rr["items"])

        tok = A.new_token()
        A.pause(B._run, rc, pick(CRASH_UNIT, CUSTOM_UNIT), tok, 600)
        wsl_root("touch /opt/devctest/boom")
        rr = A.resume(B._run, rc, tok)
        rs = {i["name"]: i for i in rr["items"]}
        check("起来就崩的：如实报告没起来", rs[CRASH_UNIT]["ok"] is False, rs.get(CRASH_UNIT))
        check("同一批里别的照常起来", rs[CUSTOM_UNIT]["ok"] and not rs[CUSTOM_UNIT]["was_up"], rs.get(CUSTOM_UNIT))
        wsl_root("rm -f /opt/devctest/boom; systemctl reset-failed %s; systemctl start %s" % (CRASH_UNIT, CRASH_UNIT))

        # 停到一半断网、面板重连回来恢复：慢的那个要停 6 秒，第 2 秒就来恢复
        tok = A.new_token()
        race = pick(SLOW_UNIT) + pick(CUSTOM_UNIT)
        box = {}
        th = threading.Thread(target=lambda: box.update(pr=A.pause(B._run, RootClient(), race, tok, 600)))
        th.start()
        time.sleep(2.5)
        mid = sys_state(SLOW_UNIT)
        rr = A.resume(B._run, rc, tok)
        th.join(60)
        time.sleep(1)
        check("撞车：恢复来的时候确实正在停", mid == "deactivating", mid)
        check("撞车：最后两个都在跑", sys_state(SLOW_UNIT) == "active" and sys_state(CUSTOM_UNIT) == "active",
              (sys_state(SLOW_UNIT), sys_state(CUSTOM_UNIT), rr["items"], (box.get("pr") or {}).get("items")))
        check("撞车：没留下文件和保险进程", state_files("/root") == "0" and watchdogs() == "0",
              (state_files("/root"), watchdogs()))
        wsl_root("systemctl stop %s %s; rm -f %s; systemctl daemon-reload"
                 % (" ".join(EXTRA_UNITS), TRANSIENT_UNIT,
                    " ".join("/etc/systemd/system/" + u for u in EXTRA_UNITS)))

        docker_section()

        # ---------- 5. 普通账号 ----------
        uc = W.WSLClient()
        info = A.detect(B._run, uc)
        t2, o2 = A.plan_targets(info)
        n2 = [(t["scope"], t["name"]) for t in t2]
        check("普通账号：不是 root", info["priv"] in ("none", "sudo"), info["priv"])
        check("普通账号：自己的用户服务能停", ("user", USER_UNIT) in n2, n2)
        if info["priv"] == "none":
            check("普通账号：系统服务只报告（要 root）", any(SYS_UNIT in o["where"] for o in o2), o2)
        mine2 = [t for t in t2 if t["scope"] == "user" and t["name"] == USER_UNIT]
        tok = A.new_token()
        pr = A.pause(B._run, uc, mine2, tok, 600)
        check("普通账号：停了自己的用户服务", pr["items"] and pr["items"][0]["ok"]
              and user_state(USER_UNIT) == "inactive", pr["items"])
        check("普通账号：系统服务没被动", sys_state(SYS_UNIT) == "active")
        rr = A.resume(B._run, uc, tok)
        check("普通账号：恢复了", rr["items"] and rr["items"][0]["ok"] and user_state(USER_UNIT) == "active",
              rr["items"])
        check("普通账号：文件删了", state_files(uhome) == "0")

        # ---------- 6. 整条跑分流程 ----------
        if real:
            print("WSL 里本来就有真的常驻助手（%d 个），跳过整合测试，免得把它们也停了" % len(real))
        else:
            tmp = tempfile.mkdtemp(prefix="agents_yabs_")
            with open(os.path.join(tmp, "fake_yabs.sh"), "w", newline="\n") as fh:
                fh.write(W.FAKE_YABS)
            wsl_root("head -c 26214400 /dev/zero > /var/tmp/.bwprobe.bin")
            B.YABS_URL = "file://%s/fake_yabs.sh" % W.to_wsl_path(tmp)
            lat = [{"group": "domestic", "host": "127.0.0.1", "port": 9}]
            bw = [("local", "file:///var/tmp/.bwprobe.bin")]
            ev = []
            try:
                r = B.run_benchmark({"id": "wsl", "name": "wsl"}, profile="standard", low_priority=False,
                                    pause_agents=True, progress_cb=ev.append, latency_targets=lat,
                                    bandwidth_targets=bw, connect=lambda s: RootClient())
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
                wsl_root("rm -f /var/tmp/.bwprobe.bin")
            ag = r.get("agents") or {}
            steps = [e.get("step") for e in ev]
            check("整合：跑分完成", r["status"] == "complete", r["status"])
            check("整合：暂停了两个", len([i for i in ag.get("paused") or [] if i["ok"]]) == 2, ag.get("paused"))
            check("整合：先暂停再预检", "agents" in steps and steps.index("agents") < steps.index("preflight"), steps)
            check("整合：清理完才恢复", "agents_resume" in steps
                  and steps.index("cleanup") < steps.index("agents_resume"), steps)
            check("整合：都恢复了", len(ag.get("resumed") or []) == 2
                  and all(i["ok"] for i in ag["resumed"]) and not ag.get("resume_error"), ag.get("resumed"))
            check("整合：记下了腾出的内存", (ag.get("mem_after_mb") or 0) > (ag.get("mem_before_mb") or 0),
                  (ag.get("mem_before_mb"), ag.get("mem_after_mb")))
            check("整合：没有误报「途中自己起来过」", not ag.get("resume_note"), ag.get("resume_note"))
            check("整合：nohup 起的那个记在「没动它」里", any(o["kind"] == "openclaw" for o in ag.get("others") or []))
            dump = json.dumps(r, ensure_ascii=False)
            check("整合：结果里没有账号名 / 家目录", (len(uname) < 3 or ('"%s"' % uname) not in dump)
                  and uhome not in dump and "/root" not in dump)
            check("整合：结果里没有 user / uid 字段",
                  all("user" not in d and "uid" not in d for d in (ag.get("detected") or [])))
            time.sleep(2)
            check("整合：服务真的在跑", sys_state(SYS_UNIT) == "active" and user_state(USER_UNIT) == "active")

            ev = []
            r = B.run_benchmark({"id": "wsl", "name": "wsl"}, profile="quick", low_priority=True,
                                pause_agents=True, progress_cb=ev.append, latency_targets=lat,
                                connect=lambda s: RootClient())
            ag = r.get("agents") or {}
            check("quick：只检测不暂停", ag.get("detected") and not ag.get("paused") and not ag.get("resumed"),
                  (len(ag.get("detected") or []), ag.get("paused")))
            check("quick：服务一直在跑", sys_state(SYS_UNIT) == "active" and user_state(USER_UNIT) == "active")
    finally:
        cleanup(uname, uhome, linger_before)
        left = wsl_root("ls -d /etc/systemd/system/*devctest* /opt/devctest /usr/local/bin/docker 2>/dev/null | wc -l"
                        ).strip()
        check("夹具都清掉了", left == "0" and watchdogs() == "0", (left, watchdogs()))
    bad = [n for ok_, n in W.results if not ok_]
    print("合计 %d 项，失败 %d 项" % (len(W.results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
