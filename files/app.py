"""Локальное приложение для учёта художественной галереи."""
import os
from pathlib import Path

import psycopg
from flask import Flask, abort, jsonify, request, send_file
from psycopg import sql
from psycopg.rows import dict_row

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
ROOT = Path(__file__).parent
KEYS = {
    "artists": ("artist_id",), "artworks": ("artwork_id",),
    "halls": ("hall_id",), "employees": ("employee_id",),
    "exhibitions": ("exhibition_id",), "visitors": ("visitor_id",),
    "tickets": ("ticket_id",), "ticket_types": ("ticket_type_id",),
    "exhibition_artworks": ("exhibition_id", "artwork_id"),
}


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


@app.get("/")
def index():
    return send_file(ROOT / "gallery_web_app.html")


@app.get("/api/data")
def data():
    with connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        result = {}
        for name, keys in KEYS.items():
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} AS t ORDER BY {}").format(
                sql.Identifier("gallery", name), sql.SQL(", ").join(map(sql.Identifier, keys)))
            result[name] = [r["row"] for r in db.execute(query)]
        # Отчёты читаются из SQL-представлений, чтобы бизнес-логика
        # расчёта каталога и продаж оставалась на стороне PostgreSQL.
        for view, ordering in (
            ("v_exhibition_catalog", "exhibition_name, display_order"),
            ("v_ticket_sales", "exhibition_name"),
        ):
            query = sql.SQL(
                "SELECT to_jsonb(t) AS row FROM {} ORDER BY {}"
            ).format(
                sql.Identifier("gallery", view),
                sql.SQL(", ").join(
                    sql.Identifier(part.strip()) for part in ordering.split(",")
                ),
            )
            result[view] = [r["row"] for r in db.execute(query)]
        return jsonify(result)


@app.post("/api/<name>")
def write(name):
    if name not in KEYS:
        abort(404)
    body = request.get_json()
    if not isinstance(body, dict):
        abort(400)
    action = body.get("action")
    values = body.get("values", {})
    old = body.get("original")
    if action not in ("insert", "update", "delete") or not isinstance(values, dict):
        abort(400)
    table = sql.Identifier("gallery", name)
    with connect() as db:
        columns = db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='gallery' "
            "AND table_name=%s AND is_identity='NO'", (name,))
        allowed = {r["column_name"] for r in columns}
        if values.keys() - allowed or (action != "delete" and not values):
            abort(400)
        if action != "insert":
            if not isinstance(old, dict) or not all(k in old for k in KEYS[name]):
                abort(400)
            where = sql.SQL(" AND ").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in KEYS[name])
            ids = [old[k] for k in KEYS[name]]
            current = db.execute(sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE {} FOR UPDATE")
                                 .format(table, where), ids).fetchone()
            if not current or current["row"] != old:
                return jsonify(error="Запись уже изменилась. Обновите страницу."), 409
        fields = sql.SQL(", ").join(map(sql.Identifier, values))
        if action == "insert":
            query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                table, fields, sql.SQL(", ").join(sql.Placeholder() for _ in values))
            db.execute(query, list(values.values()))
        elif action == "update":
            assignments = sql.SQL(", ").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in values)
            db.execute(sql.SQL("UPDATE {} SET {} WHERE {}").format(table, assignments, where),
                       [*values.values(), *ids])
        else:
            db.execute(sql.SQL("DELETE FROM {} WHERE {}").format(table, where), ids)
    return jsonify(ok=True)


@app.errorhandler(psycopg.Error)
def database_error(error):
    messages = {"23503": "Связанные записи препятствуют операции.",
                "23505": "Запись с таким ключом уже существует.",
                "23502": "Заполните обязательные поля.",
                "23514": "Значение нарушает ограничение таблицы."}
    if isinstance(error, psycopg.OperationalError):
        return jsonify(error="База недоступна. Проверьте DATABASE_URL и запуск PostgreSQL."), 503
    return jsonify(error=messages.get(error.sqlstate, "Проверьте тип, длину и диапазон значений.")), 400


if __name__ == "__main__":
    if not os.environ.get("DATABASE_URL"):
        raise SystemExit("Задайте DATABASE_URL по инструкции в README.md")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))

