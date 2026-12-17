"""
Single-file Flask API for fetching orders from the `orders` table, with
optional date-range filtering and sorting by start_date or end_date.

Assumes MySQL + mysql-connector-python, and an `orders` table containing
(at least) these columns:
    order_id, user_id, whatsapp_number, product_id, quantity,
    total_amount, order_status, start_date, end_date

Adjust column/table names and DB credentials to match your actual schema.

Endpoint:
    GET /api/orders

Query params (all optional):
    start_date   e.g. 2026-07-01           -> filter start_date >= value
    end_date     e.g. 2026-07-31           -> filter end_date <= value
    sort_by      'start_date' | 'end_date' -> default 'start_date'
    sort_order   'asc' | 'desc'            -> default 'desc'
    limit        integer                   -> max rows to return
    offset       integer                   -> default 0

Run:
    pip install flask flask-cors mysql-connector-python
    python app.py
"""

import mysql.connector
from mysql.connector import Error
from flask import Flask, jsonify, request
from flask_cors import CORS

# ---------------------------------------------------------------------------
# Config / whitelist
# ---------------------------------------------------------------------------

# Whitelist allowed values so they can be safely used inside the SQL
# string (column names / ORDER BY direction can't be parameterized with %s).
ALLOWED_SORT_COLUMNS = {"start_date", "end_date"}
ALLOWED_SORT_ORDERS = {"asc", "desc"}


def get_db_connection():
    """Create and return a new MySQL connection. Update credentials as needed."""
    return mysql.connector.connect(
        host="localhost",
        user="your_db_user",
        password="your_db_password",
        database="saladoclock_whatsapp",
    )


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------

def get_orders(
    start_date=None,
    end_date=None,
    sort_by="start_date",
    sort_order="desc",
    limit=None,
    offset=0,
):
    """
    Fetch orders from the orders table.

    Args:
        start_date (str, optional): Filter orders where start_date >= this
            value. Format: 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS'.
        end_date (str, optional): Filter orders where end_date <= this
            value. Format: 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS'.
        sort_by (str): Column to sort by. Must be 'start_date' or 'end_date'.
        sort_order (str): 'asc' or 'desc'. Defaults to 'desc' (latest first).
        limit (int, optional): Max number of rows to return. None = no limit.
        offset (int): Number of rows to skip (for pagination). Defaults to 0.

    Returns:
        list[dict]: List of order records matching the filters, sorted
        as requested. Empty list if none found or on error.

    Raises:
        ValueError: If sort_by or sort_order is not one of the allowed values.
    """
    if sort_by not in ALLOWED_SORT_COLUMNS:
        raise ValueError(
            f"Invalid sort_by '{sort_by}'. Must be one of {ALLOWED_SORT_COLUMNS}."
        )
    if sort_order.lower() not in ALLOWED_SORT_ORDERS:
        raise ValueError(
            f"Invalid sort_order '{sort_order}'. Must be one of {ALLOWED_SORT_ORDERS}."
        )
    sort_order = sort_order.upper()

    query = "SELECT * FROM orders WHERE 1=1"
    params = []

    if start_date:
        query += " AND start_date >= %s"
        params.append(start_date)

    if end_date:
        query += " AND end_date <= %s"
        params.append(end_date)

    # sort_by / sort_order come from the whitelist above, so it's safe to
    # inline them directly (never do this with raw user input).
    query += f" ORDER BY {sort_by} {sort_order}"

    if limit is not None:
        query += " LIMIT %s OFFSET %s"
        params.append(limit)
        params.append(offset)

    connection = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute(query, tuple(params))
        rows = cursor.fetchall()
        return rows
    except Error as e:
        print(f"Database error while fetching orders: {e}")
        return []
    finally:
        if connection and connection.is_connected():
            cursor.close()
            connection.close()


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------

app = Flask(__name__)

# Allow the frontend dashboard to call this API from a different origin.
# Lock this down to the actual frontend domain(s) before going to production.
CORS(app, resources={r"/api/*": {"origins": "*"}})


@app.route("/api/orders", methods=["GET"])
def api_get_orders():
    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    sort_by = request.args.get("sort_by", "start_date")
    sort_order = request.args.get("sort_order", "desc")
    limit_raw = request.args.get("limit")
    offset_raw = request.args.get("offset", "0")

    # ---- validation ----
    if sort_by not in ALLOWED_SORT_COLUMNS:
        return jsonify({
            "status": "error",
            "message": f"Invalid sort_by '{sort_by}'. Must be one of {sorted(ALLOWED_SORT_COLUMNS)}."
        }), 400

    if sort_order.lower() not in ALLOWED_SORT_ORDERS:
        return jsonify({
            "status": "error",
            "message": f"Invalid sort_order '{sort_order}'. Must be one of {sorted(ALLOWED_SORT_ORDERS)}."
        }), 400

    limit = None
    if limit_raw is not None:
        try:
            limit = int(limit_raw)
            if limit < 0:
                raise ValueError
        except ValueError:
            return jsonify({
                "status": "error",
                "message": "'limit' must be a non-negative integer."
            }), 400

    try:
        offset = int(offset_raw)
        if offset < 0:
            raise ValueError
    except ValueError:
        return jsonify({
            "status": "error",
            "message": "'offset' must be a non-negative integer."
        }), 400

    # ---- fetch ----
    try:
        orders = get_orders(
            start_date=start_date,
            end_date=end_date,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    except Exception as e:
        # Catches unexpected DB/connection errors so the frontend never
        # gets an unhandled 500 with a stack trace.
        return jsonify({"status": "error", "message": "Failed to fetch orders.", "detail": str(e)}), 500

    return jsonify({
        "status": "success",
        "count": len(orders),
        "sort_by": sort_by,
        "sort_order": sort_order.lower(),
        "orders": orders,
    }), 200


@app.route("/api/health", methods=["GET"])
def health_check():
    return jsonify({"status": "ok"}), 200


if __name__ == "__main__":
    # debug=True is for local development only — turn off in production.
    app.run(host="0.0.0.0", port=5000, debug=True)