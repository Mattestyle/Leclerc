import os
import re
import uuid
import time
import threading
from typing import Dict, List, Optional, Tuple

import requests
import pandas as pd
from flask import Flask, request, jsonify, send_file

OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "/tmp")
DEFAULT_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT_SEC", "20"))
DEFAULT_RETRIES = int(os.environ.get("HTTP_RETRIES", "2"))

API_TEMPLATE = "https://www.e.leclerc/api/rest/offer/stores/0100-0000-{code}/by-eans?eans={ean}"

EAN_RE = re.compile(r"(\d{13})")
STORE_CODE_RE = re.compile(r"^\d{4}$")

app = Flask(__name__)

_jobs: Dict[str, Dict] = {}
_jobs_lock = threading.Lock()


def ean_from_link_or_value(val: str) -> Optional[str]:
    if not val:
        return None
    s = str(val).strip()
    if re.fullmatch(r"\d{13}", s):
        return s
    m = EAN_RE.search(s)
    if m:
        return m.group(1)
    return None


def store_code_from_dept_num(dept: str, num: str) -> Optional[str]:
    if dept is None or num is None:
        return None
    d = str(dept).strip()
    n = str(num).strip()
    if not d:
        return None
    try:
        d_int = int(d)
        d = f"{d_int:02d}"
    except Exception:
        d = d.zfill(2)
    try:
        n_int = int(n)
        n = str(n_int)
    except Exception:
        n = n.strip()
    code = (d + n).zfill(4)
    if STORE_CODE_RE.match(code):
        return code
    return None


def load_input(file_path: str) -> Tuple[pd.DataFrame, List[str]]:
    xls = pd.ExcelFile(file_path)

    prod_sheet = xls.sheet_names[0]
    for s in xls.sheet_names:
        if s.lower() in ("produits", "products", "input"):
            prod_sheet = s
            break
    df_prod = pd.read_excel(file_path, sheet_name=prod_sheet)

    store_codes: List[str] = []
    magasins_sheet = None
    for s in xls.sheet_names:
        if s.lower() in ("magasins", "stores"):
            magasins_sheet = s
            break

    if magasins_sheet:
        df_mag = pd.read_excel(file_path, sheet_name=magasins_sheet)
        cols = {c.lower(): c for c in df_mag.columns}
        if "code" in cols:
            store_codes = [str(x).zfill(4) for x in df_mag[cols["code"]].dropna().astype(str).tolist()]
        elif "departement" in cols and "numero_magasin" in cols:
            tmp = []
            for _, r in df_mag.iterrows():
                code = store_code_from_dept_num(r[cols["departement"]], r[cols["numero_magasin"]])
                if code:
                    tmp.append(code)
            store_codes = tmp
    else:
        for c in df_prod.columns:
            cs = str(c).strip()
            if STORE_CODE_RE.match(cs):
                store_codes.append(cs)

    seen = set()
    dedup = []
    for c in store_codes:
        c = str(c).zfill(4)
        if c not in seen and STORE_CODE_RE.match(c):
            seen.add(c)
            dedup.append(c)
    store_codes = dedup

    if not store_codes:
        raise ValueError("Aucun magasin fourni. Ajoute une feuille 'magasins' (departement, numero_magasin) ou des colonnes 4 chiffres (0103...) dans la feuille produits.")

    return df_prod, store_codes


def api_get_store_offer(ean: str, store_code: str, timeout: float, retries: int) -> Dict:
    url = API_TEMPLATE.format(code=store_code, ean=ean)
    last_err = None
    for _ in range(max(1, retries + 1)):
        try:
            r = requests.get(url, headers={"accept": "application/json"}, timeout=timeout)
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                continue
            return {"ok": True, "json": r.json(), "url": url}
        except Exception as e:
            last_err = str(e)
    return {"ok": False, "error": last_err or "request failed", "url": url}


def parse_offer_payload(payload: Dict) -> Dict:
    items = (payload or {}).get("items") or []
    if not items:
        return {"status": "pas_vendu", "price": None, "stock": None, "title": "", "brand": ""}
    it = items[0]
    product = it.get("product") or {}
    offer = it.get("offer") or {}
    title = str(product.get("title") or "")
    brand = str(product.get("brand") or "")

    elected = offer.get("electedOffer") or {}
    stock = elected.get("stock", None)

    price_obj = offer.get("price") or {}
    price = price_obj.get("price", None)

    if price is None:
        if stock == 0:
            status = "rupture"
        else:
            status = "prix_absent"
    else:
        status = "ok"

    return {"status": status, "price": price, "stock": stock, "title": title, "brand": brand}


def build_result(df_prod: pd.DataFrame, store_codes: List[str], timeout: float, retries: int) -> pd.DataFrame:
    cols = {c.lower(): c for c in df_prod.columns}
    if "lien" in cols:
        col_src = cols["lien"]
    elif "url" in cols:
        col_src = cols["url"]
    elif "ean" in cols:
        col_src = cols["ean"]
    else:
        col_src = df_prod.columns[0]

    rows = []
    for _, r in df_prod.iterrows():
        src = r.get(col_src, "")
        ean = ean_from_link_or_value(src)
        if not ean:
            rows.append({"Lien": str(src), "EAN": "", "Erreur": "EAN introuvable dans la ligne"})
            continue

        base = {"Lien": str(src), "EAN": ean}
        any_title = ""
        any_brand = ""

        for code in store_codes:
            res = api_get_store_offer(ean, code, timeout=timeout, retries=retries)
            if not res["ok"]:
                base[f"Statut_{code}"] = "erreur"
                base[f"Prix_{code}"] = ""
                base[f"Stock_{code}"] = ""
                base[f"Erreur_{code}"] = res.get("error", "")
                continue

            parsed = parse_offer_payload(res["json"])
            any_title = any_title or parsed.get("title", "")
            any_brand = any_brand or parsed.get("brand", "")

            base[f"Statut_{code}"] = parsed["status"]
            base[f"Prix_{code}"] = parsed["price"] if parsed["price"] is not None else ""
            base[f"Stock_{code}"] = parsed["stock"] if parsed["stock"] is not None else ""
            base[f"Erreur_{code}"] = ""

        base["Titre"] = any_title
        base["Marque"] = any_brand
        rows.append(base)

    core = ["Lien", "EAN", "Marque", "Titre"]
    per_store = []
    for code in store_codes:
        per_store += [f"Statut_{code}", f"Prix_{code}", f"Stock_{code}", f"Erreur_{code}"]

    df = pd.DataFrame(rows)
    ordered = [c for c in (core + per_store) if c in df.columns] + [c for c in df.columns if c not in set(core + per_store)]
    return df[ordered]


def _run_job(job_id: str, input_path: str, timeout: float, retries: int):
    try:
        df_prod, store_codes = load_input(input_path)
        total = len(df_prod)

        with _jobs_lock:
            _jobs[job_id]["state"] = "running"
            _jobs[job_id]["progress"] = {"current": 0, "total": total}

        out_df = build_result(df_prod, store_codes, timeout=timeout, retries=retries)

        out_path = os.path.join(OUTPUT_DIR, f"result_{job_id}.xlsx")
        with pd.ExcelWriter(out_path, engine="openpyxl") as w:
            out_df.to_excel(w, index=False, sheet_name="resultats")
            pd.DataFrame({"store_code": store_codes}).to_excel(w, index=False, sheet_name="magasins")

        with _jobs_lock:
            _jobs[job_id]["state"] = "done"
            _jobs[job_id]["output_path"] = out_path
    except Exception as e:
        with _jobs_lock:
            _jobs[job_id]["state"] = "error"
            _jobs[job_id]["error"] = str(e)


@app.get("/")
def home():
    return jsonify({
        "service": "leclerc-store-prices-api",
        "status": "ok",
        "endpoints": {
            "POST /run": "Upload Excel multipart: -F file=@input.xlsx. Feuille 'produits' (colonne Lien/URL/EAN). Feuille 'magasins' (departement, numero_magasin) OU colonnes 4 chiffres (0103...) dans produits.",
            "GET /status/<run_id>": "Etat + progression",
            "GET /download/<run_id>": "Télécharge l'Excel quand prêt"
        }
    })


@app.post("/run")
def run():
    timeout = DEFAULT_TIMEOUT
    retries = DEFAULT_RETRIES

    if request.args.get("timeout"):
        try:
            timeout = float(request.args["timeout"])
        except Exception:
            pass
    if request.args.get("retries"):
        try:
            retries = int(request.args["retries"])
        except Exception:
            pass

    if "file" not in request.files:
        return jsonify({"ok": False, "error": "Fichier manquant (multipart field 'file')"}), 400

    f = request.files["file"]
    job_id = uuid.uuid4().hex[:10]
    input_path = os.path.join(OUTPUT_DIR, f"input_{job_id}.xlsx")
    f.save(input_path)

    with _jobs_lock:
        _jobs[job_id] = {
            "state": "queued",
            "created_at": time.time(),
            "progress": {"current": 0, "total": 0},
            "output_path": "",
            "error": ""
        }

    t = threading.Thread(target=_run_job, args=(job_id, input_path, timeout, retries), daemon=True)
    t.start()

    return jsonify({
        "ok": True,
        "run_id": job_id,
        "status_url": f"/status/{job_id}",
        "download_url": f"/download/{job_id}"
    })


@app.get("/status/<run_id>")
def status(run_id: str):
    with _jobs_lock:
        job = _jobs.get(run_id)
    if not job:
        return jsonify({"ok": False, "error": "run_id inconnu"}), 404
    return jsonify({"ok": True, "run_id": run_id, **job})


@app.get("/download/<run_id>")
def download(run_id: str):
    with _jobs_lock:
        job = _jobs.get(run_id)
    if not job:
        return jsonify({"ok": False, "error": "run_id inconnu"}), 404
    if job.get("state") != "done":
        return jsonify({"ok": False, "state": job.get("state"), "error": job.get("error",""), "hint": "Vérifie /status/<run_id>"}), 409
    path = job.get("output_path")
    if not path or not os.path.exists(path):
        return jsonify({"ok": False, "error": "Fichier introuvable"}), 404
    return send_file(path, as_attachment=True, download_name=f"result_{run_id}.xlsx")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
