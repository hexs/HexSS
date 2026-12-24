from pathlib import Path
from flask import Flask, abort, jsonify, render_template, send_from_directory
from dataset_manager import DATASETS_DIR, DATASET_SPECS, ensure_datasets, get_dataset_payload, list_datasets

ROOT = Path(__file__).resolve().parent
app = Flask(__name__)


@app.route("/")
def index():
    tpl = ROOT / "templates" / "index.html"
    if tpl.exists():
        return render_template("index.html")
    return (
        "<!doctype html><html lang='th'><head><meta charset='utf-8'>"
        "<title>Phase 1A Ready</title>"
        "<style>body{font-family:sans-serif;max-width:720px;margin:40px auto;line-height:1.6;padding:0 16px}</style>"
        "</head><body>"
        "<h2>Phase 1A Backend พร้อมทำงานแล้ว</h2>"
        "<p>ระบบสร้างชุดภาพตัวอย่าง OK/NG และ API คำนวณค่าความสว่าง 1 มิติเรียบร้อยแล้ว (รอติดตั้ง UI ใน Phase 1B)</p>"
        "<ul>"
        "<li><a href='/api/datasets'>ดูรายการชุดข้อมูลทั้งหมด (/api/datasets)</a></li>"
        "<li><a href='/api/datasets/easy_case'>ดูข้อมูลชุดที่ 1: งานง่าย (/api/datasets/easy_case)</a></li>"
        "<li><a href='/api/datasets/hard_case'>ดูข้อมูลชุดที่ 2: งานปราบเซียน (/api/datasets/hard_case)</a></li>"
        "</ul></body></html>"
    )


@app.route("/api/datasets")
def api_datasets():
    return jsonify({"datasets": list_datasets()})


@app.route("/api/datasets/<dataset_id>")
def api_dataset_detail(dataset_id: str):
    payload = get_dataset_payload(dataset_id)
    if payload is None:
        abort(404, description="Dataset not found")
    return jsonify(payload)


@app.route("/api/datasets/regenerate", methods=["POST"])
def api_regenerate():
    ensure_datasets(force=True)
    return jsonify({"status": "ok", "datasets": list_datasets()})


@app.route("/datasets/<dataset_id>/<label>/<path:filename>")
def serve_dataset_image(dataset_id: str, label: str, filename: str):
    if dataset_id not in DATASET_SPECS or label not in ("ok", "ng"):
        abort(404)
    folder = DATASETS_DIR / dataset_id / label
    return send_from_directory(folder, filename)


if __name__ == "__main__":
    ensure_datasets()
    app.run(host="127.0.0.1", port=5000, debug=True)
