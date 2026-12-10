#!/usr/bin/env python3
"""轻量保活：写一个心跳文件刷新 plugged 面板的 last_activity，防止服务器 72h 闲置被 park。
不花 token，不需要 Chrome / sing-box / 住宅代理，纯 stdlib，几秒完成。
实测：只读 API 不刷新闲置计时，写/删文件才刷新。
env: PLUGGED_COOKIE (必填)
"""
import os, json, time, urllib.request, urllib.error

PANEL = "https://panel.plugged.host"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
COOKIE = os.environ.get("PLUGGED_COOKIE", "").strip()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def api(path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        PANEL + path, data=data, method=method,
        headers={"Cookie": f"calagopus_session={COOKIE}", "User-Agent": UA,
                 "Accept": "application/json",
                 "Origin": PANEL, "Referer": PANEL + "/",
                 **({"Content-Type": "application/json"} if data else {})})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read() or b"{}")


def main():
    if not COOKIE:
        log("FATAL: PLUGGED_COOKIE 未设置"); return 1
    try:
        servers = api("/api/client/servers").get("servers", {}).get("data", [])
    except Exception as e:
        log("[keepalive] 列服务器失败:", repr(e)[:150]); return 1
    if not servers:
        log("[keepalive] 无服务器"); return 1

    ok_all = True
    for sv in servers:
        uuid, name = sv.get("uuid"), sv.get("name")
        body = f"hb {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n".encode()
        req = urllib.request.Request(
            f"{PANEL}/api/client/servers/{uuid}/files/write?file=%2F.hermes_keepalive",
            data=body, method="POST",
            headers={"Cookie": f"calagopus_session={COOKIE}", "User-Agent": UA,
                     "Accept": "application/json", "Content-Type": "text/plain",
                     "Origin": PANEL, "Referer": PANEL + "/"})
        try:
            urllib.request.urlopen(req, timeout=25).read()
            lim = api(f"/api/client/servers/{uuid}/limbo").get("limbo", {})
            la = lim.get("last_activity")
            log(f"[keepalive] {name} ({uuid[:8]}) last_activity={la}")
            if not la:
                ok_all = False
                log(f"  ⚠ state={lim.get('state')} parked={lim.get('parked')} (可能已被 park，需手动 restore)")
        except urllib.error.HTTPError as e:
            ok_all = False
            log(f"[keepalive] {name} FAIL http {e.code}: "
                f"{e.read().decode(errors='replace')[:160]}")
        except Exception as e:
            ok_all = False
            log(f"[keepalive] {name} err", repr(e)[:140])

    log("[keepalive] done", "OK" if ok_all else "PARTIAL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
