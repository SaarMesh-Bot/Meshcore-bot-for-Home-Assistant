#!/usr/bin/env python3
"""Source patch: an "ACK measurement" page in the web viewer (Settings -> ACK measurement; see modules/ack_probe.py).

Runs after patch_webviewer_problems.py (it anchors on the Setup route and the Problems menu item). GET /ackprobe (the
page), GET /api/ackprobe?days=1|7|30 (summary) and GET /api/ackprobe/export?days=N&anon=1 (all records as JSON lines,
contacts pseudonymised unless anon=0) - for handing the data to the MeshCore developers.
"""
import pathlib
import sys

ROOT = pathlib.Path.cwd()


def patch(path: str, old: str, new: str) -> None:
    p = ROOT / path
    text = p.read_text()
    count = text.count(old)
    if count != 1:
        sys.exit(
            f"PATCH FAILED - anchor text found {count} time(s) in {path} "
            f"(expected 1; upstream code likely changed):\n{old!r}"
        )
    p.write_text(text.replace(old, new))
    print(f"Patched {path}")


patch(
    "modules/web_viewer/app.py",
    """        @self.app.route('/setup')""",
    """        @self.app.route('/ackprobe')
        def ackprobe_page():
            \"\"\"(add-on) ACK measurement: ACK/timeout/retry data of the bot's DMs (modules/ack_probe.py).\"\"\"
            return render_template('ackprobe.html')

        @self.app.route('/api/ackprobe')
        def api_ackprobe():
            import sqlite3 as _sqlite3
            from contextlib import closing as _closing
            from modules import ack_probe
            try:
                days = min(max(request.args.get('days', 7, type=int) or 7, 1), 365)
                with _closing(_sqlite3.connect(self.db_path, timeout=30)) as conn:
                    return jsonify(ack_probe.summary(conn, days))
            except Exception as e:
                self.logger.error(f"Error in /api/ackprobe: {e}", exc_info=True)
                return jsonify({'error': 'Internal error - see server logs'}), 500

        @self.app.route('/api/ackprobe/export')
        def api_ackprobe_export():
            import json as _json
            import sqlite3 as _sqlite3
            from contextlib import closing as _closing
            from flask import Response as _Response
            from modules import ack_probe
            try:
                days = min(max(request.args.get('days', 30, type=int) or 30, 1), 365)
                anon = request.args.get('anon', '1') != '0'
                with _closing(_sqlite3.connect(self.db_path, timeout=30)) as conn:
                    rows = ack_probe.export_rows(conn, days, anon)
                body = "\\n".join(_json.dumps(r, separators=(',', ':'), ensure_ascii=False) for r in rows) + "\\n"
                return _Response(body, mimetype='application/x-ndjson', headers={
                    'Content-Disposition': f'attachment; filename=ackprobe-{days}d.jsonl'})
            except Exception as e:
                self.logger.error(f"Error in /api/ackprobe/export: {e}", exc_info=True)
                return jsonify({'error': 'Internal error - see server logs'}), 500

        @self.app.route('/setup')""",
)

patch(
    "modules/web_viewer/templates/base.html",
    """                                    <i class="fas fa-triangle-exclamation fa-fw me-2"></i>Problems
                                </a>
                            </li>""",
    """                                    <i class="fas fa-triangle-exclamation fa-fw me-2"></i>Problems
                                </a>
                            </li>
                            <li>
                                <a class="dropdown-item {{ 'active' if request.path == '/ackprobe' }}" href="/ackprobe">
                                    <i class="fas fa-stopwatch fa-fw me-2"></i>ACK measurement
                                </a>
                            </li>""",
)
