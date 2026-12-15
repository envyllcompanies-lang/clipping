"""Component subcommands."""

from __future__ import annotations

import json


def register(sub):
    w = sub.add_parser("worker", help="run a worker daemon")
    w.add_argument("role", choices=["server", "m1", "all"])
    w.add_argument("--once", action="store_true")
    w.set_defaults(fn=_worker)

    br = sub.add_parser("browser", help="TikTok web posting and YouTube Private-to-Public flips (clipping.browserpost)")
    br.add_argument("action", choices=["login", "run"])
    br.add_argument("--show", action="store_true", help="run with a visible window")
    br.set_defaults(fn=_browser)

    dsh = sub.add_parser("dashboard", help="dashboard (doc 23)")
    dsh.add_argument("action", choices=["serve", "create-owner"])
    dsh.add_argument("--email")
    dsh.add_argument("--host", default="0.0.0.0")
    dsh.add_argument("--port", type=int, default=8000)
    dsh.set_defaults(fn=_dashboard)

    ac = sub.add_parser("accounts", help="account provisioning tool (doc 27)")
    ac.add_argument("action", choices=["provision", "reveal", "codes"])
    ac.add_argument("--code")
    ac.add_argument("--platform")
    ac.add_argument("--no-handles", action="store_true")
    ac.set_defaults(fn=_accounts)

    rn = sub.add_parser("run", help="make clips from one window file (offline)")
    rn.add_argument("window")
    rn.add_argument("--out", default="var/clip-run")
    rn.add_argument("--language", default="en")
    rn.add_argument("--creator", default="streamer")
    rn.add_argument("--platform", default="twitch")
    rn.add_argument("--style", default="house")
    rn.add_argument("--layout", choices=["stacked", "full", "small_cam", "letterbox"])
    rn.add_argument("--peak", type=float, help="moment peak (s into the window), if known")
    rn.set_defaults(fn=_run)

    cn = sub.add_parser("connect", help="connect a platform account without the dashboard (copy-paste OAuth)")
    cn.add_argument("action", choices=["link", "finish", "status"])
    cn.add_argument(
        "platform", nargs="?", choices=["youtube", "instagram", "facebook", "threads", "tiktok", "snapchat"]
    )
    cn.add_argument("url", nargs="?", help="finish: the full address the browser landed on after approving")
    cn.add_argument("--channel", default="gta6-en")
    cn.set_defaults(fn=_connect)

    st = sub.add_parser("style", help="style study (doc 13)")
    st.add_argument("action", choices=["study", "seed"])
    st.add_argument("name", nargs="?")
    st.add_argument("dir", nargs="?", help="folder of sample videos for one reference channel")
    st.set_defaults(fn=_style)

    r = sub.add_parser("radar", help="creator radar")
    r.add_argument("action", choices=["poll", "rank", "show"])
    r.add_argument("--language")
    r.set_defaults(fn=_radar)


def _worker(a):
    from clipping import worker

    if a.role != "all":
        return worker.loop(a.role, once=a.once)
    # one host does everything (e.g. Railway, no MacBook): the renderer runs as a child process so a CPU-heavy
    # encode never stalls recording/scheduling; it is restarted if it exits
    import subprocess
    import sys
    import threading
    import time

    def renderer():
        while True:
            p = subprocess.Popen([sys.executable, "-m", "clipping.cli", "worker", "m1"])
            p.wait()
            time.sleep(5)

    threading.Thread(target=renderer, daemon=True).start()
    worker.loop("server", once=a.once)


def _connect(a):
    from clipping.core import db
    from clipping.produce import sync_channels
    from clipping.publish import oauth

    with db.connect() as c:
        sync_channels(c)
        if a.action == "status":
            for r in db.all_(
                c,
                """SELECT a.platform, a.status, a.handle, a.token_ref IS NOT NULL connected FROM account a
                   JOIN channel ch ON ch.id=a.channel_id WHERE ch.key=%s ORDER BY a.platform""",
                a.channel,
            ):
                print(
                    f"{r['platform']:10s} {'connected' if r['connected'] else 'not connected':14s} {r['handle'] or ''}"
                )
            return
        acc = db.scalar(
            c,
            "SELECT a.id FROM account a JOIN channel ch ON ch.id=a.channel_id WHERE ch.key=%s AND a.platform=%s",
            a.channel,
            a.platform,
        )
        if acc is None:
            raise SystemExit(f"no {a.platform} account row for channel {a.channel}")
        if a.action == "link":
            print(oauth.manual_link(c, a.platform, acc))
        else:
            res = oauth.finish_manual(c, a.platform, a.url or "")
            c.commit()
            print(res["message"])


def _style(a):
    if a.action == "seed":  # docs/research/gta6-clip-examples.md -> labelled seed examples + priors
        from clipping.style import seed

        d = seed.load()
        print(f"loaded {len(d['examples'])} seed examples -> config/{seed.OUT}")
        return
    from pathlib import Path

    from clipping.core import config
    from clipping.style import analyze

    vids = sorted(p for p in Path(a.dir).iterdir() if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"))
    if not vids:
        print("no videos in", a.dir)
        return
    res = [analyze.analyze(str(v)) for v in vids]
    prof = analyze.profile_from(res, a.name, f"style study of {len(vids)} local files ({a.dir})")
    config.save(f"styles/{a.name}.yaml", prof)
    print(f"wrote config/styles/{a.name}.yaml from {len(vids)} videos")


def _run(a):
    from clipping import run

    res = run.run_window(
        a.window,
        a.out,
        language=a.language,
        creator=a.creator,
        platform=a.platform,
        style_name=a.style,
        layout=a.layout,
        peak_t=a.peak,
    )
    for v, x in res.get("versions", {}).items():
        print(f"{v}: {x['path']} {x['duration']:.1f}s layout={x['layout']} valid={x['validation']['passed']}")
    pk = res.get("packaging", {})
    if pk.get("fields"):
        print("hook:", pk["hook_text"].replace("\n", " / "))
        for plat, f in pk["fields"].items():
            print(f"  {plat}: {json.dumps(f, ensure_ascii=False)[:160]}")
    if res.get("discarded"):
        print("discarded:", res["discarded"])


def _dashboard(a):
    if a.action == "serve":
        import uvicorn

        uvicorn.run("clipping.dashboard.app:app", host=a.host, port=a.port)
        return
    from clipping.core import db
    from clipping.dashboard import auth

    with db.conn() as c:
        import getpass

        pw = getpass.getpass("Owner password: ")
        uid, secret = auth.create_user(c, a.email, pw, owner=True)
        print(f"Owner created (id {uid}). Add this to your authenticator app:")
        print(f"otpauth://totp/Clipping:{a.email}?secret={secret}&issuer=Clipping")


def _accounts(a):
    from clipping.accounts import provision
    from clipping.core import db

    with db.conn() as c:
        if a.action == "provision":
            print(
                json.dumps(
                    provision.provision(c, gmail=provision.gmail_client(c), check_handles=not a.no_handles),
                    indent=2,
                )
            )
            print("worksheets:", provision.WORKSHEETS)
        elif a.action == "reveal":
            print(provision.reveal_password(c, a.code, a.platform, "cli"))
        elif a.action == "codes":
            gm = provision.gmail_client(c)
            if not gm:
                print("connect the owner inbox first (Gmail OAuth)")
                return
            import time

            for raw in gm.recent_raw(int(time.time()) - 3600):
                r = provision.route_code(c, raw)
                if r:
                    print(f"{r['code']}:{r['platform']} -> {r['value']}")
            provision.purge_codes(c)


def _radar(a):
    from clipping.core import db
    from clipping.radar import service, sources

    with db.conn() as c:
        if a.action == "poll":
            srcs = sources.live_sources()
            if not srcs:
                print("no Twitch/Kick keys in .env; nothing to poll")
                return
            print(len(service.poll_live(c, srcs, service.resolve_game_ids(srcs))), "live GTA 6 creators")
        elif a.action == "rank":
            res = service.daily_rank(c)
            print(json.dumps({k: [s.creator_id for s in v if s.selected] for k, v in res.items()}))
        else:
            for r in db.all_(
                c,
                """SELECT cs.*, cr.handle FROM creator_score cs JOIN creator cr ON cr.id=cs.creator_id
                                   WHERE date=(SELECT max(date) FROM creator_score) AND (%s::text IS NULL OR cs.language=%s)
                                   ORDER BY cs.language, cs.rank""",
                a.language,
                a.language,
            ):
                print(
                    f"{r['language']} #{r['rank']:>3} {r['handle']:<20} {r['score']:.3f} {'*' if r['selected'] else ' '} {r['selection_reason'] or ''}"
                )


def _browser(a):
    from clipping.browserpost import browser, runner

    if not browser.available():
        print("Playwright isn't installed: run  ~/clipping/.venv/bin/pip install playwright")
        return
    if a.action == "login":
        runner.login()
    else:
        print(json.dumps(runner.run_once(headless=not a.show)))
