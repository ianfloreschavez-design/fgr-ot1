import os
from flask import Flask, jsonify, request, send_from_directory
import mysql.connector
from mysql.connector import Error

app = Flask(__name__, static_folder=".", static_url_path="")

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", "3306")),
    "database": os.environ.get("DB_NAME", "fgr_spa_ot"),
    "user": os.environ.get("DB_USER", "root"),
    "password": os.environ.get("DB_PASSWORD", ""),
}

# Opcional: activa SSL si tu proveedor MySQL remoto lo exige (ej. DB_SSL=true)
if os.environ.get("DB_SSL", "").lower() in ("1", "true", "yes"):
    DB_CONFIG["ssl_disabled"] = False


def get_db_connection():
    return mysql.connector.connect(**DB_CONFIG)


def parse_iso_date(val, fallback="2026-10-28"):
    if not val or not isinstance(val, str):
        return fallback
    val = val.strip()
    if len(val) >= 10 and val[4] == "-" and val[7] == "-":
        return val[:10]
    parts = val.split("/")
    if len(parts) == 3:
        d, m, y = parts
        return f"{y.zfill(4)}-{m.zfill(2)}-{d.zfill(2)}"
    return fallback


def format_cl_date(iso_str):
    if not iso_str:
        return ""
    s = str(iso_str)[:10]
    parts = s.split("-")
    if len(parts) == 3:
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return s


def normalize_time(val, fallback="09:00:00"):
    if not val or not isinstance(val, str):
        return fallback
    t = val.strip()
    if len(t) == 5:
        return f"{t}:00"
    return t


@app.route("/")
def serve_index():
    return send_from_directory(".", "index.html")


@app.route("/healthz", methods=["GET"])
def healthcheck():
    return jsonify({"ok": True, "service": "fgr-spa-web"}), 200


@app.route("/api/documentos", methods=["GET"])
def list_documentos():
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT * FROM documentos ORDER BY id DESC")
        docs = cursor.fetchall()

        doc_ids = [d["id"] for d in docs]
        items_by_doc = {doc_id: [] for doc_id in doc_ids}

        if doc_ids:
            placeholders = ",".join(["%s"] * len(doc_ids))
            cursor.execute(
                f"SELECT * FROM documento_items WHERE documento_id IN ({placeholders}) ORDER BY numero_item ASC, id ASC",
                doc_ids,
            )
            for row in cursor.fetchall():
                items_by_doc[row["documento_id"]].append({
                    "desc": row.get("descripcion") or "",
                    "unit": row.get("unidad") or "UNI",
                    "qty": float(row.get("cantidad") or 0),
                    "price": int(round(float(row.get("valor_unitario") or 0))),
                })

        cursor.execute("SELECT COALESCE(MAX(CAST(folio AS UNSIGNED)), 1402) AS max_folio FROM documentos")
        max_row = cursor.fetchone()
        max_folio = int(max_row["max_folio"] or 1402)
        next_folio = max(1403, max_folio + 1)

        records = []
        for d in docs:
            emission_iso = str(d.get("fecha_emision") or "")
            exec_iso = str(d.get("fecha_ejecucion") or "")
            emission_cl = format_cl_date(emission_iso)
            exec_cl = format_cl_date(exec_iso)
            h_ini = str(d.get("hora_inicio") or "09:00:00")[:5]
            h_fin = str(d.get("hora_termino") or "12:00:00")[:5]
            dur = d.get("duracion_texto") or ""

            schedule = d.get("horario_texto")
            if not schedule:
                schedule = f"{exec_cl} · {h_ini} a {h_fin}" + (f" ({dur})" if dur else "")

            records.append({
                "folio": str(d.get("folio") or ""),
                "docType": d.get("tipo_documento") or "PRESUPUESTO",
                "emissionDate": emission_cl,
                "execDate": exec_cl,
                "client": d.get("cliente") or "",
                "rut": d.get("rut_cliente") or "No informado",
                "address": d.get("direccion_completa") or d.get("direccion") or "En terreno",
                "schedule": schedule,
                "items": items_by_doc.get(d["id"], []),
                "neto": int(round(float(d.get("neto") or 0))),
                "iva": int(round(float(d.get("iva") or 0))),
                "total": int(round(float(d.get("total") or 0))),
                "amountWords": d.get("monto_palabras") or "CERO PESOS",
                "description": d.get("informe_cambios") or d.get("descripcion") or "",
                "receiverName": d.get("receptor_nombre") or "Receptor en terreno",
                "receiverMeta": d.get("receptor_meta") or "Recepción Conforme",
                "techName": d.get("responsable_tecnico") or "Sr. Fernando · FGR SPA",
                "signed": bool(d.get("firmado")),
                "sigData": d.get("firma_base64") or "",
                "photos": {
                    "before": d.get("foto_antes") or "",
                    "after": d.get("foto_despues") or "",
                },
            })

        return jsonify({"ok": True, "records": records, "nextFolio": next_folio})

    except Error as e:
        return jsonify({"ok": False, "error": f"Error MySQL: {e}"}), 500
    except Exception as e:
        return jsonify({"ok": False, "error": f"Error servidor Python: {e}"}), 500
    finally:
        if cursor:
            cursor.close()
        if conn and conn.is_connected():
            conn.close()


@app.route("/api/documentos", methods=["POST"])
def create_documento():
    conn = None
    cursor = None
    try:
        data = request.get_json(silent=True) or {}

        folio_str = str(data.get("folio") or "1403").strip()
        doc_type = str(data.get("docType") or "ORDEN DE TRABAJO / PRESUPUESTO").strip()
        fecha_emision = parse_iso_date(data.get("emissionDateISO") or data.get("emissionDate"))
        fecha_ejecucion = parse_iso_date(data.get("execDateISO") or data.get("execDate"))
        hora_inicio = normalize_time(data.get("startTime"), "09:00:00")
        hora_termino = normalize_time(data.get("endTime"), "11:30:00")
        duracion_texto = str(data.get("duration") or "")
        horario_texto = str(data.get("schedule") or "")

        cliente = str(data.get("client") or "").strip()
        rut_cliente = str(data.get("rut") or "No informado").strip()
        ciudad = str(data.get("city") or "Arica").strip()
        direccion = str(data.get("rawAddress") or data.get("address") or "").strip()
        direccion_completa = str(data.get("address") or direccion or "En terreno").strip()

        items = data.get("items") if isinstance(data.get("items"), list) else []
        neto = int(round(float(data.get("neto") or 0)))
        iva = int(round(float(data.get("iva") or 0)))
        total = int(round(float(data.get("total") or 0)))
        monto_palabras = str(data.get("amountWords") or "CERO PESOS").strip()
        informe_cambios = str(data.get("description") or "").strip()

        receptor_nombre = str(data.get("receiverName") or "Receptor en terreno").strip()
        receptor_rut = str(data.get("receiverRut") or "").strip()
        receptor_cargo = str(data.get("receiverRole") or "").strip()
        receptor_meta = str(data.get("receiverMeta") or "Recepción Conforme").strip()
        responsable_tecnico = str(data.get("techName") or "Sr. Fernando · FGR SPA").strip()
        firmado = 1 if data.get("signed") else 0
        firma_base64 = str(data.get("sigData") or "")

        photos = data.get("photos") if isinstance(data.get("photos"), dict) else {}
        foto_antes = str(photos.get("before") or "")
        foto_despues = str(photos.get("after") or "")

        if not cliente:
            return jsonify({"ok": False, "error": "Falta el nombre del cliente."}), 400

        conn = get_db_connection()
        conn.start_transaction()
        cursor = conn.cursor()

        sql_doc = """
            INSERT INTO documentos (
                folio, tipo_documento, fecha_emision, fecha_ejecucion,
                hora_inicio, hora_termino, duracion_texto, horario_texto,
                cliente, rut_cliente, ciudad, direccion, direccion_completa,
                neto, iva, total, monto_palabras, informe_cambios,
                receptor_nombre, receptor_rut, receptor_cargo, receptor_meta,
                responsable_tecnico, firmado, firma_base64, foto_antes, foto_despues
            ) VALUES (
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
        """

        cursor.execute(sql_doc, (
            folio_str, doc_type, fecha_emision, fecha_ejecucion,
            hora_inicio, hora_termino, duracion_texto, horario_texto,
            cliente, rut_cliente, ciudad, direccion, direccion_completa,
            neto, iva, total, monto_palabras, informe_cambios,
            receptor_nombre, receptor_rut, receptor_cargo, receptor_meta,
            responsable_tecnico, firmado, firma_base64, foto_antes, foto_despues
        ))

        documento_id = cursor.lastrowid

        sql_item = """
            INSERT INTO documento_items (
                documento_id, numero_item, descripcion, unidad, cantidad, valor_unitario, subtotal
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        """

        for idx, it in enumerate(items, start=1):
            desc = str(it.get("desc") or "Servicio técnico").strip()
            unit = str(it.get("unit") or "UNI").strip()
            qty = max(0.0, float(it.get("qty") or 0))
            price = max(0, int(round(float(it.get("price") or 0))))
            subtotal = int(round(qty * price))
            cursor.execute(sql_item, (documento_id, idx, desc, unit, qty, price, subtotal))

        conn.commit()

        try:
            next_folio = int(folio_str) + 1
        except ValueError:
            next_folio = 1403

        return jsonify({
            "ok": True,
            "id": documento_id,
            "folio": folio_str,
            "nextFolio": next_folio,
        })

    except Error as e:
        if conn:
            conn.rollback()
        return jsonify({"ok": False, "error": f"Error MySQL al guardar: {e}"}), 500
    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({"ok": False, "error": f"Error servidor Python al guardar: {e}"}), 500
    finally:
        if cursor:
            cursor.close()
        if conn and conn.is_connected():
            conn.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() in ("1", "true", "yes")
    app.run(host="0.0.0.0", port=port, debug=debug_mode)