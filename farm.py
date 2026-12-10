#!/usr/bin/env python3
"""plugged.host 每日 token 自动刷（方案 C，GitHub Actions 版）

流程：
 1) 从住宅订阅 URL 拉节点 → 生成 sing-box 配置 → 起本地 socks（10801+）
 2) 对每个 provider（cuty / adfocus）：POST /tokens/earn 拿赞助链接
 3) 用 SeleniumBase UC 模式 + 住宅 socks 出口打开赞助页，过 Turnstile/倒计时，
    拿到 claim URL
 4) 用同一浏览器（CDP 注入 panel cookie）打开 claim URL 完成兑换
 5) 最后领每日 streak

环境变量（Actions secret / 本地 export）：
  PLUGGED_COOKIE   calagopus_session 的值
  PLUGGED_SUB_URL  住宅订阅地址（v2rayN UA 可拉，base64）
  SINGBOX_BIN      sing-box 二进制路径（默认 ./sing-box）
  CHROME_BIN       Chrome 路径（本地 snap 版传；GA 留空自动探测）
  TG_BOT_TOKEN / TG_CHAT_ID   可选：跑完发简报
"""
import os, re, sys, json, time, base64, subprocess, argparse, urllib.request, urllib.error

SB_BIN = os.environ.get("SINGBOX_BIN", "./sing-box")
CHROME_BIN = os.environ.get("CHROME_BIN", "").strip()
PANEL = "https://panel.plugged.host"
COOKIE = os.environ.get("PLUGGED_COOKIE", "").strip()
SUB_URL = os.environ.get("PLUGGED_SUB_URL", "").strip()
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


# ---------------- HTTP ----------------
def api(path, method="GET", body=None, cookie=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(PANEL + path, data=data, method=method,
                                 headers={"Cookie": f"calagopus_session={cookie or COOKIE}",
                                          "User-Agent": UA, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"_http": e.code, "_body": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return {"_err": repr(e)[:200]}


def get_tokens():
    return api("/api/client/account/tokens").get("tokens", {})


def earn(provider):
    r = api("/api/client/account/tokens/earn", "POST", {"provider": provider})
    e = r.get("earn") or {}
    return e.get("url"), e.get("nonce")


# ---------------- sing-box ----------------
def fetch_sub(url):
    req = urllib.request.Request(url, headers={"User-Agent": "v2rayN/6.0"})
    raw = urllib.request.urlopen(req, timeout=30).read()
    try:
        return base64.b64decode(raw).decode("utf-8", "replace")
    except Exception:
        return raw.decode("utf-8", "replace")


def build_singbox(sub_text, cfg_path="./sb.json"):
    lines = [l.strip() for l in sub_text.splitlines() if "://" in l]
    inbounds, outbounds, rules = [], [], []
    ports = []
    for i, l in enumerate(lines):
        try:
            body = l.split("://", 1)[1]
            uuid_, rest = body.split("@", 1)
            hostport = rest.split("?", 1)[0].split("#")[0]
            host, port = hostport.rsplit(":", 1)
        except Exception:
            continue
        tag = f"n{i}"
        lp = 10801 + i
        inbounds.append({"type": "socks", "tag": f"in{i}", "listen": "127.0.0.1", "listen_port": lp})
        outbounds.append({"type": "vless", "tag": tag, "server": host, "server_port": int(port),
                          "uuid": uuid_, "packet_encoding": "xudp"})
        rules.append({"inbound": [f"in{i}"], "outbound": tag})
        ports.append((lp, re.sub(r"^.*#", "", l)))
    outbounds.append({"type": "direct", "tag": "direct"})
    cfg = {"log": {"level": "warn"}, "inbounds": inbounds, "outbounds": outbounds, "route": {"rules": rules}}
    json.dump(cfg, open(cfg_path, "w"), indent=1)
    return ports


def start_singbox(cfg_path="./sb.json"):
    p = subprocess.Popen([SB_BIN, "run", "-c", cfg_path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(4)
    return p


def pick_residential_port(ports):
    """测每个 socks 出口的 IP，挑第一个非机房、可用的。"""
    for lp, name in ports:
        ip = None
        try:
            req = urllib.request.Request("https://ipinfo.io/json")
            # urllib 走 socks 需 pysocks；这里改用 curl 子进程更稳
            out = subprocess.run(["curl", "-s", "-m", "12", "--proxy", f"socks5h://127.0.0.1:{lp}",
                                  "https://ipinfo.io/json"], capture_output=True, text=True).stdout
            j = json.loads(out)
            ip = j.get("ip")
            org = (j.get("org") or "").lower()
            if ip and not any(x in org for x in ["amazon", "google", "microsoft", "digitalocean", "ovh", "hetzner", "cloud"]):
                log(f"[proxy] use {lp} {name} ip={ip} org={j.get('org')}")
                return lp
        except Exception:
            continue
    # 兜底：返回第一个能拿到 IP 的
    for lp, name in ports:
        try:
            out = subprocess.run(["curl", "-s", "-m", "12", "--proxy", f"socks5h://127.0.0.1:{lp}",
                                  "https://ipinfo.io/json"], capture_output=True, text=True).stdout
            if '"ip"' in out:
                log(f"[proxy] fallback {lp} {name}")
                return lp
        except Exception:
            continue
    return None


# ---------------- browser farm ----------------
def run_farm(provider, earn_url, proxy_port, out_path):
    from seleniumbase import Driver
    kw = dict(uc=True, headless=False, browser="chrome", no_sandbox=True, disable_gpu=True,
              proxy=f"socks5://127.0.0.1:{proxy_port}")
    if CHROME_BIN:
        kw["binary_location"] = CHROME_BIN
        kw["driver_version"] = "156"
    d = Driver(**kw)
    try:
        d.get(earn_url)
        time.sleep(5)
        log(f"[{provider}] page:", d.current_url)
        # cuty: 先点 Continue with Ads / Continue
        for label in ["Continue with Ads", "Continue"]:
            try:
                d.execute_script("""var t=arguments[0];
                  var b=[...document.querySelectorAll('button,a')].find(x=>(x.innerText||'').trim()===t);
                  if(b)b.click();""", label)
                time.sleep(2)
            except Exception:
                pass
        # 若存在 Turnstile（cuty），用 UC 手势点
        for _ in range(3):
            try:
                tok = d.execute_script("""var i=document.querySelector('input[name="cf-turnstile-response"],input[id^="cf-chl-widget-"]');return i?(i.value||''):'';""")
                if tok and len(tok) > 100:
                    break
                d.uc_gui_click_captcha()
                time.sleep(5)
            except Exception:
                time.sleep(3)
        # 倒计时/Go/跳转循环
        for step in range(20):
            u = d.current_url
            if "panel.plugged.host" in u and "claim=" in u:
                open(out_path, "w").write(u)
                log(f"[{provider}] SUCCESS claim:", u[:120])
                return u
            act = d.execute_script("""var txt=document.body.innerText||'';
              var btns=[...document.querySelectorAll('button,a,input[type=submit],[role=button]')];
              var go=btns.find(x=>/^\\s*Go\\s*[-–>»]+\\s*$/i.test((x.innerText||'').trim()));
              if(go){go.click();return 'go';}
              if(/Seconds/i.test(txt))return 'WAIT';
              var pats=['Continue','continue now','You can continue now','Skip','Get link','I am not a robot'];
              for(var p of pats){var b=btns.find(x=>((x.innerText||x.value||'')+'').toLowerCase().includes(p.toLowerCase()));if(b){b.click();return 'click:'+p;}}
              return '';""")
            if act == "WAIT":
                time.sleep(6); continue
            if not act:
                time.sleep(4); continue
            time.sleep(4)
        # 兜底扫页面里的 claim 链接
        link = d.execute_script("""var a=[...document.querySelectorAll('a')].find(x=>(x.href||'').includes('claim='));return a?a.href:null;""")
        if link:
            open(out_path, "w").write(link)
            log(f"[{provider}] claim from link:", link[:120])
            return link
        log(f"[{provider}] FAIL no claim")
        return None
    finally:
        try: d.quit()
        except Exception: pass


def claim(claim_url, proxy_port=None):
    """用浏览器打开 claim URL（CDP 注入 cookie）完成兑换，返回兑换后余额。"""
    from seleniumbase import Driver
    kw = dict(uc=True, headless=False, browser="chrome", no_sandbox=True, disable_gpu=True)
    if proxy_port:
        kw["proxy"] = f"socks5://127.0.0.1:{proxy_port}"
    if CHROME_BIN:
        kw["binary_location"] = CHROME_BIN
        kw["driver_version"] = "156"
    d = Driver(**kw)
    try:
        # 先到 panel 域，注入 cookie，再打开 claim
        d.get(PANEL + "/")
        time.sleep(2)
        d.execute_cdp_cmd("Network.setCookie", {"name": "calagopus_session", "value": COOKIE,
                                                "domain": ".plugged.host", "path": "/",
                                                "secure": True, "httpOnly": True})
        d.get(claim_url)
        time.sleep(6)
        return True
    except Exception as e:
        log("[claim] err", repr(e)[:120])
        return False
    finally:
        try: d.quit()
        except Exception: pass


def notify(msg):
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    cid = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    try:
        data = json.dumps({"chat_id": cid, "text": msg}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        log("[notify] err", repr(e)[:120])


def keepalive():
    """写一个心跳文件到服务器，刷新面板 last_activity，防止 72h 闲置被 park（不花 token）。
    实测：只读 API 不刷新闲置计时，但写/删文件会刷新。"""
    servers = api("/api/client/servers").get("servers", {}).get("data", [])
    if not servers:
        log("[keepalive] 无服务器"); return None
    sv = servers[0]
    uuid, name = sv.get("uuid"), sv.get("name")
    body = f"hb {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n".encode()
    req = urllib.request.Request(
        f"{PANEL}/api/client/servers/{uuid}/files/write?file=%2F.hermes_keepalive",
        data=body, method="POST",
        headers={"Cookie": f"calagopus_session={COOKIE}", "User-Agent": UA,
                 "Accept": "application/json", "Content-Type": "text/plain"})
    try:
        urllib.request.urlopen(req, timeout=25).read()
        # 读回 limbo 确认 last_activity 已刷新
        lim = api(f"/api/client/servers/{uuid}/limbo").get("limbo", {})
        log(f"[keepalive] {name} last_activity={lim.get('last_activity')}")
        return lim.get("last_activity")
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:200]
        log(f"[keepalive] FAIL http {e.code}: {msg}")
        return {"_http": e.code, "_body": msg}
    except Exception as e:
        log("[keepalive] err", repr(e)[:120]); return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", default="cuty,adfocus")
    ap.add_argument("--max-each", type=int, default=0, help="每个 provider 最多刷几次（0=按每日额度）")
    args = ap.parse_args()

    if not COOKIE:
        log("FATAL: PLUGGED_COOKIE 未设置"); return 1
    if not SUB_URL:
        log("FATAL: PLUGGED_SUB_URL 未设置"); return 1

    # 先保活：写心跳文件刷新面板闲置计时（不花 token），防止 72h 被 park
    try:
        keepalive()
    except Exception as e:
        log("[keepalive] wrapper err", repr(e)[:120])

    before = get_tokens()
    log(f"[start] balance={before.get('tokens')} frac={before.get('token_fraction')}")
    if not before:
        log("FATAL: 读不到 tokens（cookie 失效？）"); return 1

    # 生成并起 sing-box
    sub = fetch_sub(SUB_URL)
    ports = build_singbox(sub, "./sb.json")
    log(f"[singbox] {len(ports)} nodes configured")
    proc = start_singbox("./sb.json")
    port = pick_residential_port(ports)
    if not port:
        log("FATAL: 没有可用住宅出口"); proc.terminate(); return 1

    # 各 provider 剩余额度
    caps = {p["provider"]: (p["granted_today"], p["daily_cap"]) for p in before.get("providers", [])}
    results = []
    for prov in args.providers.split(","):
        prov = prov.strip()
        if prov not in caps:
            continue
        used, cap = caps[prov]
        remaining = cap - used
        if args.max_each:
            remaining = min(remaining, args.max_each)
        log(f"[plan] {prov}: {used}/{cap} → 刷 {remaining} 次")
        for k in range(remaining):
            u, nonce = earn(prov)
            if not u:
                log(f"[{prov}] earn 失败/限流，停"); break
            log(f"[{prov}] earn url={u}")
            cl = run_farm(prov, u, port, f"/tmp/claim_{prov}.txt")
            if cl:
                ok = claim(cl, port)
                log(f"[{prov}] claim {'ok' if ok else 'fail'}")
                results.append((prov, bool(ok)))
            else:
                results.append((prov, False))
            time.sleep(3)

    # streak
    try:
        st = before.get("streak") or {}
        if st.get("claimable"):
            api("/api/client/account/tokens/streak", "POST", {})
            log("[streak] claimed")
    except Exception as e:
        log("[streak] err", repr(e)[:80])

    after = get_tokens()
    gained = (after.get("tokens", 0) or 0) - (before.get("tokens", 0) or 0)
    log(f"[done] {before.get('tokens')} → {after.get('tokens')} (+{gained})")
    try: proc.terminate()
    except Exception: pass

    msg = (f"plugged 刷 token 完成\n"
           f"余额 {before.get('tokens')} → {after.get('tokens')} (+{gained})\n"
           f"明细: " + ", ".join(f"{p}:{'✓' if ok else '✗'}" for p, ok in results))
    notify(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
