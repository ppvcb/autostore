# -*- coding: utf-8 -*-
"""
mysql_sync.py — Optional MySQL mirror for AutoStore.

When MySQL credentials are configured in settings, key data is
mirrored there. JSON remains the primary store; MySQL is for
safety, reporting and survival across bot updates.

All functions are safe to call when mysql-connector-python is NOT
installed — they raise ImportError with a helpful message.
"""
from __future__ import annotations
import json
import time


def _connector():
    """Import mysql.connector or raise ImportError with a clear message."""
    try:
        import mysql.connector
        return mysql.connector
    except ImportError:
        raise ImportError(
            "mysql-connector-python is not installed. "
            "Run: pip install mysql-connector-python==9.3.0"
        )


def get_connection(cfg: dict):
    """Return a mysql.connector connection using a settings dict.

    cfg keys: host, port, db (database name), user, pass (password)
    """
    mc = _connector()
    return mc.connect(
        host=str(cfg.get("mysql_host") or cfg.get("host") or "localhost"),
        port=int(cfg.get("mysql_port") or cfg.get("port") or 3306),
        database=str(cfg.get("mysql_db") or cfg.get("db") or ""),
        user=str(cfg.get("mysql_user") or cfg.get("user") or ""),
        password=str(cfg.get("mysql_pass") or cfg.get("password") or cfg.get("pass") or ""),
        charset="utf8mb4",
        use_unicode=True,
        connection_timeout=10,
        autocommit=True,
    )


def ensure_tables(conn) -> None:
    """Create tables if they do not exist yet with proper utf8mb4 encoding."""
    cursor = conn.cursor()
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id BIGINT PRIMARY KEY,
                name VARCHAR(255),
                username VARCHAR(255),
                balance DECIMAL(12,4),
                joined BIGINT,
                ref_code VARCHAR(50),
                blocked TINYINT DEFAULT 0,
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id VARCHAR(64) PRIMARY KEY,
                user_id BIGINT,
                product_id INT,
                product_name VARCHAR(255),
                qty INT,
                total DECIMAL(12,4),
                status VARCHAR(32),
                created BIGINT,
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS deposits (
                id VARCHAR(64) PRIMARY KEY,
                user_id BIGINT,
                amount DECIMAL(12,4),
                currency VARCHAR(16),
                method VARCHAR(64),
                status VARCHAR(32),
                created BIGINT,
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INT PRIMARY KEY,
                name VARCHAR(255),
                cat VARCHAR(100),
                price DECIMAL(12,4),
                stock INT,
                emoji VARCHAR(32),
                on_sale TINYINT,
                created BIGINT,
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS categories (
                id VARCHAR(100) PRIMARY KEY,
                name VARCHAR(255),
                emoji VARCHAR(32),
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                `key` VARCHAR(100) PRIMARY KEY,
                `val` LONGTEXT,
                updated BIGINT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS promo_codes (
                code VARCHAR(100) PRIMARY KEY,
                amount DECIMAL(12,4),
                max_uses INT,
                used_count INT DEFAULT 0,
                created BIGINT,
                note VARCHAR(200),
                data JSON
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        # Ensure existing tables convert to utf8mb4 so emojis and Bengali characters never turn into ????
        for tbl in ("users", "orders", "deposits", "products", "categories", "settings", "promo_codes"):
            try:
                cursor.execute(f"ALTER TABLE `{tbl}` CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            except Exception:
                pass
        conn.commit()
    finally:
        cursor.close()


def sync_user(conn, user_dict: dict) -> None:
    """Upsert one user row."""
    uid = user_dict.get("id")
    if not uid:
        return
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO users (id, name, username, balance, joined, ref_code, blocked, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                name=VALUES(name), username=VALUES(username),
                balance=VALUES(balance), joined=VALUES(joined),
                ref_code=VALUES(ref_code), blocked=VALUES(blocked),
                data=VALUES(data)
        """, (
            int(uid),
            str(user_dict.get("name") or "")[:255],
            str(user_dict.get("username") or "")[:255],
            float(user_dict.get("balance") or 0),
            int(user_dict.get("joined") or 0),
            str(user_dict.get("ref_code") or "")[:50],
            1 if user_dict.get("blocked") else 0,
            json.dumps(user_dict, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cursor.close()


def sync_order(conn, order_dict: dict) -> None:
    """Upsert one order row."""
    oid = order_dict.get("id")
    if not oid:
        return
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO orders (id, user_id, product_id, product_name, qty, total, status, created, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                user_id=VALUES(user_id), product_id=VALUES(product_id),
                product_name=VALUES(product_name), qty=VALUES(qty),
                total=VALUES(total), status=VALUES(status),
                created=VALUES(created), data=VALUES(data)
        """, (
            str(oid)[:64],
            int(order_dict.get("user_id") or 0),
            int(order_dict.get("product_id") or order_dict.get("pid") or 0),
            str(order_dict.get("name") or "")[:255],
            int(order_dict.get("qty") or 1),
            float(order_dict.get("total") or 0),
            str(order_dict.get("status") or "")[:32],
            int(order_dict.get("time") or order_dict.get("created") or 0),
            json.dumps(order_dict, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cursor.close()


def sync_deposit(conn, deposit_dict: dict) -> None:
    """Upsert one deposit row."""
    did = deposit_dict.get("id")
    if not did:
        return
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO deposits (id, user_id, amount, currency, method, status, created, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                user_id=VALUES(user_id), amount=VALUES(amount),
                currency=VALUES(currency), method=VALUES(method),
                status=VALUES(status), created=VALUES(created),
                data=VALUES(data)
        """, (
            str(did)[:64],
            int(deposit_dict.get("user_id") or 0),
            float(deposit_dict.get("amount") or 0),
            str(deposit_dict.get("currency") or "")[:16],
            str(deposit_dict.get("method") or "")[:64],
            str(deposit_dict.get("status") or "")[:32],
            int(deposit_dict.get("time") or deposit_dict.get("created") or 0),
            json.dumps(deposit_dict, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cursor.close()


def sync_product(conn, product_dict: dict) -> None:
    """Upsert one product row."""
    pid = product_dict.get("id")
    if pid is None:
        return
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO products (id, name, cat, price, stock, emoji, on_sale, created, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                name=VALUES(name), cat=VALUES(cat), price=VALUES(price),
                stock=VALUES(stock), emoji=VALUES(emoji),
                on_sale=VALUES(on_sale), created=VALUES(created),
                data=VALUES(data)
        """, (
            int(pid),
            str(product_dict.get("name") or "")[:255],
            str(product_dict.get("cat") or "")[:100],
            float(product_dict.get("price") or 0),
            int(product_dict.get("stock") or 0),
            str(product_dict.get("emoji") or "📦")[:32],
            1 if product_dict.get("on", True) else 0,
            int(product_dict.get("created") or 0),
            json.dumps(product_dict, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cursor.close()


def sync_delete_order(conn, order_id):
    cur = conn.cursor()
    cur.execute("DELETE FROM orders WHERE id=%s", (str(order_id),))
    conn.commit()
    cur.close()


def sync_delete_user(conn, user_id):
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE id=%s", (int(user_id),))
    conn.commit()
    cur.close()


def sync_delete_product(conn, product_id):
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM products WHERE id=%s", (int(product_id),))
        conn.commit()
    finally:
        cur.close()


def sync_category(conn, cat_dict: dict) -> None:
    cid = cat_dict.get("id")
    if not cid:
        return
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO categories (id, name, emoji, data)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                name=VALUES(name), emoji=VALUES(emoji), data=VALUES(data)
        """, (
            str(cid)[:100],
            str(cat_dict.get("name") or "")[:255],
            str(cat_dict.get("emoji") or "📁")[:32],
            json.dumps(cat_dict, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cur.close()


def sync_save_promo_code(conn, pc: dict) -> None:
    code = str(pc.get("code") or "").strip().upper()
    if not code:
        return
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO promo_codes
            (code, amount, max_uses, used_count, created, note, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                amount=VALUES(amount), max_uses=VALUES(max_uses),
                used_count=VALUES(used_count), note=VALUES(note), data=VALUES(data)
        """, (
            code,
            float(pc.get("amount") or 0),
            int(pc.get("max_uses") or 1),
            len(pc.get("uses") or []),
            int(pc.get("created") or 0),
            str(pc.get("note") or "")[:200],
            json.dumps(pc, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        cur.close()


def sync_delete_promo_code(conn, code: str) -> None:
    code = str(code or "").strip().upper()
    if not code:
        return
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM promo_codes WHERE code=%s", (code,))
        conn.commit()
    finally:
        cur.close()


def clear_all(cfg: dict, tables: list = None) -> dict:
    """Delete data from MySQL tables.
    tables: list of table names to clear, or None for all.
    Passes: ['users','orders','deposits','products'] = factory reset
    """
    try:
        conn = get_connection(cfg)
        try:
            ensure_tables(conn)
            cur = conn.cursor()
            all_tables = tables or ['orders', 'deposits', 'users', 'products', 'promo_codes']
            cleared = {}
            for tbl in all_tables:
                if tbl in ('users', 'orders', 'deposits', 'products', 'categories', 'promo_codes'):
                    cur.execute(f"DELETE FROM `{tbl}`")
                    cleared[tbl] = cur.rowcount
            conn.commit()
            cur.close()
            return {"ok": True, "cleared": cleared}
        finally:
            conn.close()
    except ImportError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def test_connection(cfg: dict) -> dict:
    """Test MySQL connection with given credentials.

    Returns {"ok": True/False, "error": "...", "tables": [...]}
    """
    try:
        conn = get_connection(cfg)
        try:
            ensure_tables(conn)
            cursor = conn.cursor()
            try:
                cursor.execute("SHOW TABLES")
                tables = [row[0] for row in cursor.fetchall()]
            finally:
                cursor.close()
            return {"ok": True, "tables": tables}
        finally:
            conn.close()
    except ImportError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def full_sync(cfg: dict, db_data: dict) -> dict:
    """Sync ALL data from the JSON db_data dict to MySQL.

    db_data is the raw dict from storage (db.data).
    Returns {"ok": True, "synced": {"users": N, "orders": N, "deposits": N, "products": N, "settings": N}}
    """
    try:
        conn = get_connection(cfg)
        try:
            ensure_tables(conn)
            counts = {"users": 0, "orders": 0, "deposits": 0, "products": 0, "settings": 0}

            # Sync users (stored as a dict {uid: user_dict})
            users = db_data.get("users") or {}
            if isinstance(users, dict):
                for user_dict in users.values():
                    try:
                        sync_user(conn, user_dict)
                        counts["users"] += 1
                    except Exception:
                        pass
            elif isinstance(users, list):
                for user_dict in users:
                    try:
                        sync_user(conn, user_dict)
                        counts["users"] += 1
                    except Exception:
                        pass

            # Sync orders (stored as a list)
            for order in (db_data.get("orders") or []):
                try:
                    sync_order(conn, order)
                    counts["orders"] += 1
                except Exception:
                    pass

            # Sync deposits (stored as a list)
            for deposit in (db_data.get("deposits") or []):
                try:
                    sync_deposit(conn, deposit)
                    counts["deposits"] += 1
                except Exception:
                    pass

            # Sync products (stored as a list)
            for product in (db_data.get("products") or []):
                try:
                    sync_product(conn, product)
                    counts["products"] += 1
                except Exception:
                    pass

            # Sync categories (stored as a list) — always keep in sync
            for cat in (db_data.get("categories") or []):
                try:
                    sync_category(conn, cat)
                except Exception:
                    pass

            # Sync settings — the shop configuration (payment methods,
            # channels, rates, button icons, etc.) must survive a file wipe.
            settings = db_data.get("settings") or {}
            if settings:
                cur = conn.cursor()
                try:
                    _ts = int(time.time())
                    for _k, _v in settings.items():
                        if str(_k).startswith("mysql_"):
                            continue   # never store credentials in plain table
                        try:
                            _val = json.dumps(_v, ensure_ascii=False)
                            cur.execute(
                                "INSERT INTO `settings` (`key`,`val`,`updated`) "
                                "VALUES (%s, %s, %d) "
                                "ON DUPLICATE KEY UPDATE `val`=VALUES(`val`), `updated`=VALUES(`updated`)"
                                % ("%s", "%s", _ts),
                                (str(_k), _val)
                            )
                            counts["settings"] += 1
                        except Exception:
                            pass
                    conn.commit()
                finally:
                    cur.close()

            # Sync promo_codes
            promo_list = db_data.get("promo_codes") or []
            cur3 = conn.cursor()
            try:
                active_codes = []
                for pc in promo_list:
                    code = str(pc.get("code") or "").strip().upper()
                    if not code:
                        continue
                    active_codes.append(code)
                    try:
                        cur3.execute(
                            "INSERT INTO promo_codes "
                            "(code, amount, max_uses, used_count, created, note, data) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                            "ON DUPLICATE KEY UPDATE "
                            "amount=VALUES(amount), max_uses=VALUES(max_uses), "
                            "used_count=VALUES(used_count), note=VALUES(note), data=VALUES(data)",
                            (
                                code,
                                float(pc.get("amount") or 0),
                                int(pc.get("max_uses") or 1),
                                len(pc.get("uses") or []),
                                int(pc.get("created") or 0),
                                str(pc.get("note") or "")[:200],
                                json.dumps(pc, ensure_ascii=False),
                            )
                        )
                    except Exception:
                        pass
                if active_codes:
                    ph = ",".join(["%s"] * len(active_codes))
                    cur3.execute(f"DELETE FROM promo_codes WHERE code NOT IN ({ph})", tuple(active_codes))
                else:
                    cur3.execute("DELETE FROM promo_codes")
                conn.commit()
            finally:
                cur3.close()

            return {"ok": True, "synced": counts}
        finally:
            conn.close()
    except ImportError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def restore_from_mysql(cfg: dict) -> dict | None:
    """Restore full database from MySQL back to a JSON-compatible dict.

    Called by storage._load() when database.json is missing/empty but
    MySQL is configured — so a bot redeploy never loses data.

    Returns a db_data dict (same shape as database.json) or None on failure.
    """
    try:
        conn = get_connection(cfg)
        try:
            ensure_tables(conn)
            cur = conn.cursor(dictionary=True)

            # ---- users (JSON stores as dict {str(id): user_dict}) ----
            cur.execute("SELECT data FROM users")
            users = {}
            for row in cur.fetchall():
                try:
                    u = json.loads(row["data"])
                    if u.get("id"):
                        users[str(u["id"])] = u
                except Exception:
                    pass

            # ---- orders (JSON stores as list) ----
            cur.execute("SELECT data FROM orders ORDER BY created ASC")
            orders = []
            for row in cur.fetchall():
                try:
                    orders.append(json.loads(row["data"]))
                except Exception:
                    pass

            # ---- deposits (JSON stores as list) ----
            cur.execute("SELECT data FROM deposits ORDER BY created ASC")
            deposits = []
            for row in cur.fetchall():
                try:
                    deposits.append(json.loads(row["data"]))
                except Exception:
                    pass

            # ---- products (JSON stores as list) ----
            cur.execute("SELECT data FROM products ORDER BY id ASC")
            products = []
            for row in cur.fetchall():
                try:
                    products.append(json.loads(row["data"]))
                except Exception:
                    pass

            # ---- categories (JSON stores as list) ----
            cur.execute("SELECT data FROM categories")
            categories = []
            for row in cur.fetchall():
                try:
                    categories.append(json.loads(row["data"]))
                except Exception:
                    pass

            cur.close()

            # ---- settings (shop configuration) ----
            settings = {}
            try:
                cur2 = conn.cursor(dictionary=True)
                cur2.execute("SELECT `key`,`val` FROM `settings`")
                for row in cur2.fetchall():
                    k = row.get("key")
                    if not k:
                        continue
                    try:
                        settings[k] = json.loads(row.get("val") or "null")
                    except Exception:
                        settings[k] = row.get("val")
                cur2.close()
            except Exception:
                pass

            # Consider MySQL "empty" only when NO meaningful data exists
            # — not users AND not products AND not categories AND not settings.
            # Having default categories in MySQL alone is enough to restore from.
            has_data = bool(users or orders or products or categories or settings)
            if not has_data:
                # MySQL is truly empty — nothing to restore
                return None

            # ---- promo_codes ----
            promo_codes = []
            try:
                cur3 = conn.cursor(dictionary=True)
                cur3.execute("SELECT data FROM promo_codes")
                for row in cur3.fetchall():
                    try:
                        promo_codes.append(json.loads(row["data"]))
                    except Exception:
                        pass
                cur3.close()
            except Exception:
                pass

            return {
                "users": users,
                "orders": orders,
                "deposits": deposits,
                "products": products,
                "categories": categories,
                "settings": settings if settings else None,
                "promo_codes": promo_codes,
            }
        finally:
            conn.close()
    except ImportError:
        return None
    except Exception:
        return None


# ---------------------------------------------------------------
#  SQL dump export / import  (the database backup format)
#  The shop's data lives in MySQL, so a backup is a .sql dump —
#  exactly like TempEmail's data.sql — NOT a JSON download.
#  (The dump/export writer was removed with the rest of the SQL
#  exporter — the panel's own Export/Import buttons use the JSON
#  database file, which is what the bot reads.)
# ---------------------------------------------------------------


