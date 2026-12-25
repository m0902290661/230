# app.py
from flask import Flask, request, jsonify
from flask_cors import CORS
import sqlite3
import datetime
import json
import random
import smtplib
from email.mime.text import MIMEText

app = Flask(__name__)
CORS(app)

DB_FILE = 'system.db'
RESET_CODES = {}
ADMIN_DELETE_PASSWORD = "990607"  # 防呆刪除密碼
_schema_ready = False

COMMUNITY_BROADCAST_ID = "ALL"
MAX_MESSAGE_LENGTH = 2000
MAX_TITLE_LENGTH = 120
ALLOWED_REACTIONS = ['❤️', '👍', '😂', '😮', '🔥', '👏']

# ==================== 🛠️ SMTP 郵件伺服器設定 ====================
# 請依據您的郵件服務商修改此處設定（下方以 Gmail 作為範例）
SMTP_SERVER = "smtp.gmail.com"       
SMTP_PORT = 587                      
SMTP_USER = "m0902290661@gmail.com"   # 改成您的信箱
SMTP_PASSWORD = "ndcj kvqv hqrr clxf" # 改成您的信箱密碼（Gmail 需使用「應用程式密碼」）
# ============================================================

def get_db_connection():
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn

def get_user_role(username):
    try:
        if int(username) >= 493028:
            return "admin"
    except (ValueError, TypeError):
        pass
    return "student"

def ensure_schema(conn):
    global _schema_ready
    if _schema_ready:
        return
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS private_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT,
            sender TEXT,
            username TEXT,
            title TEXT,
            content TEXT
        )
    """)
    cursor.execute("PRAGMA table_info(private_messages)")
    existing_cols = {row[1] for row in cursor.fetchall()}

    migrations = [
        ("sender_username", "TEXT DEFAULT ''"),
        ("created_at", "TEXT DEFAULT ''"),
        ("reply_to", "INTEGER DEFAULT NULL"),
        ("is_read", "INTEGER DEFAULT 0"),
        ("reactions", "TEXT DEFAULT '{}'"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE private_messages ADD COLUMN {col_name} {col_def}")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_pm_username ON private_messages (username)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_pm_sender_username ON private_messages (sender_username)")
    conn.commit()
    _schema_ready = True

def parse_reactions(raw):
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {
                k: [str(u) for u in v]
                for k, v in parsed.items()
                if k in ALLOWED_REACTIONS and isinstance(v, list) and len(v) > 0
            }
    except (ValueError, TypeError):
        pass
    return {}

def serialize_private_message(row, nickname_map=None):
    receiver_username = str(row['username']).strip() if row['username'] is not None else ''
    if receiver_username == COMMUNITY_BROADCAST_ID:
        receiver_name = "班級公開廣場"
    elif nickname_map and receiver_username in nickname_map:
        receiver_name = nickname_map[receiver_username]
    else:
        receiver_name = receiver_username

    sender_username = str(row['sender_username'] or '').strip()
    sender_display = row['sender'] or ''
    if not sender_display and sender_username and nickname_map and sender_username in nickname_map:
        sender_display = nickname_map[sender_username]

    return {
        "id": row['id'],
        "date": row['date'] or '',
        "created_at": row['created_at'] or row['date'] or '',
        "sender": sender_display,
        "sender_username": sender_username,
        "username": receiver_username,
        "receiver_name": receiver_name,
        "title": row['title'] or '',
        "content": row['content'] or '',
        "reply_to": row['reply_to'],
        "is_read": bool(row['is_read']),
        "reactions": parse_reactions(row['reactions'])
    }

def can_user_view_message(row, current_user):
    receiver = str(row['username'] or '').strip()
    sender = str(row['sender_username'] or '').strip()
    return receiver == COMMUNITY_BROADCAST_ID or receiver == current_user or (sender != '' and sender == current_user)

@app.route('/', methods=['POST'])
def handle_api():
    conn = None
    try:
        params = request.get_json(force=True)
        action = params.get('action')
        conn = get_db_connection()
        ensure_schema(conn)
        cursor = conn.cursor()

        # 動作一：登入驗證
        if action == "login":
            username = str(params.get('username')).strip()
            password = str(params.get('password')).strip()
            cursor.execute("SELECT * FROM users WHERE username = ? AND password = ?", (username, password))
            user = cursor.fetchone()
            if user:
                is_first = user['is_first_login'].lower() == 'true'
                role = get_user_role(username)

                return jsonify({
                    "status": "success", "message": "驗證成功！", 
                    "nickname": user['nickname'], "isFirstLogin": is_first, 
                    "rowIndex": user['username'], "role": role
                })
            return jsonify({"status": "fail", "message": "帳號或密碼錯誤。"})

        # 動作二：首次登入更新密碼與郵件
        elif action == "updateProfile":
            username = str(params.get('rowIndex')).strip()
            new_password = params.get('newPassword')
            email = params.get('email')
            cursor.execute(
                "UPDATE users SET password = ?, is_first_login = 'false', email = ? WHERE username = ?",
                (new_password, email, username)
            )
            conn.commit()
            return jsonify({"status": "success", "message": "資料更新成功！"})

        # 動作三：抓取班級公告
        elif action == "getAnnouncements":
            cursor.execute("SELECT id, date, author, title, content FROM announcements ORDER BY id DESC")
            rows = cursor.fetchall()
            list_data = [{"id": r['id'], "date": r['date'], "author": r['author'], "title": r['title'], "content": r['content']} for r in rows]
            return jsonify({"status": "success", "data": list_data})

        # 動作四：抓取個人私人訊息與社群對話
        elif action == "getPrivateMessages":
            current_user = str(params.get('username', '')).strip()
            include_sent = bool(params.get('includeSent', False))

            cursor.execute("SELECT username, nickname FROM users")
            nickname_map = {
                str(u['username']).strip(): (u['nickname'] or str(u['username']).strip())
                for u in cursor.fetchall()
            }

            if include_sent:
                cursor.execute("""
                    SELECT id, date, sender, username, title, content, sender_username, created_at, reply_to, is_read, reactions
                    FROM private_messages
                    WHERE username = ? OR sender_username = ? OR username = ?
                    ORDER BY id DESC
                """, (current_user, current_user, COMMUNITY_BROADCAST_ID))
            else:
                cursor.execute("""
                    SELECT id, date, sender, username, title, content, sender_username, created_at, reply_to, is_read, reactions
                    FROM private_messages
                    WHERE username = ?
                    ORDER BY id DESC
                """, (current_user,))
            rows = cursor.fetchall()
            p_messages = [serialize_private_message(r, nickname_map) for r in rows]
            return jsonify({"status": "success", "data": p_messages})

        # 動作四之二：抓取社群成員清單（僅公開學號、暱稱、身分，絕不回傳密碼與信箱）
        elif action == "getCommunityUsers":
            cursor.execute("SELECT username, nickname FROM users ORDER BY username ASC")
            rows = cursor.fetchall()
            users_list = [{
                "username": str(r['username']).strip(),
                "nickname": r['nickname'] or str(r['username']).strip(),
                "role": get_user_role(r['username'])
            } for r in rows]
            return jsonify({"status": "success", "data": users_list})

        # 動作四之三：用戶間互傳私訊／發布班級公開廣場動態
        elif action == "sendPrivateMessage":
            sender_username = str(params.get('sender_username', '')).strip()
            receiver_username = str(params.get('receiver_username', '')).strip()
            title = str(params.get('title', '') or '').strip()
            content = str(params.get('content', '') or '').strip()
            raw_reply_to = params.get('reply_to', None)

            if not sender_username:
                return jsonify({"status": "fail", "message": "缺少發送者帳號資訊。"})
            if not receiver_username:
                return jsonify({"status": "fail", "message": "請選擇接收對象。"})
            if not content:
                return jsonify({"status": "fail", "message": "訊息內容不能為空！"})
            if len(content) > MAX_MESSAGE_LENGTH:
                return jsonify({"status": "fail", "message": f"訊息內容過長，上限為 {MAX_MESSAGE_LENGTH} 字。"})
            if len(title) > MAX_TITLE_LENGTH:
                return jsonify({"status": "fail", "message": f"訊息標題過長，上限為 {MAX_TITLE_LENGTH} 字。"})

            cursor.execute("SELECT username, nickname FROM users WHERE username = ?", (sender_username,))
            sender_row = cursor.fetchone()
            if not sender_row:
                return jsonify({"status": "fail", "message": "找不到發送者帳號，請重新登入。"})

            sender_nickname = sender_row['nickname'] or sender_username

            if receiver_username == COMMUNITY_BROADCAST_ID:
                receiver_name = "班級公開廣場"
            else:
                if receiver_username == sender_username:
                    return jsonify({"status": "fail", "message": "無法傳送私訊給自己，請選擇其他成員。"})
                cursor.execute("SELECT username, nickname FROM users WHERE username = ?", (receiver_username,))
                receiver_row = cursor.fetchone()
                if not receiver_row:
                    return jsonify({"status": "fail", "message": "找不到指定的接收對象帳號。"})
                receiver_name = receiver_row['nickname'] or receiver_username

            reply_to = None
            if raw_reply_to is not None and str(raw_reply_to).strip() != '':
                try:
                    candidate = int(raw_reply_to)
                    cursor.execute(
                        "SELECT id, username, sender_username FROM private_messages WHERE id = ?",
                        (candidate,)
                    )
                    ref_row = cursor.fetchone()
                    if ref_row and can_user_view_message(ref_row, sender_username):
                        reply_to = candidate
                except (ValueError, TypeError):
                    reply_to = None

            now = datetime.datetime.now()
            date_str = now.strftime("%Y/%m/%d")
            created_at = now.strftime("%Y/%m/%d %H:%M:%S")

            cursor.execute("""
                INSERT INTO private_messages
                    (date, sender, username, title, content, sender_username, created_at, reply_to, is_read, reactions)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (date_str, sender_nickname, receiver_username, title, content, sender_username, created_at, reply_to, 0, '{}'))
            new_id = cursor.lastrowid
            conn.commit()

            return jsonify({
                "status": "success",
                "message": "訊息已送出！",
                "data": {
                    "id": new_id,
                    "date": date_str,
                    "created_at": created_at,
                    "sender": sender_nickname,
                    "sender_username": sender_username,
                    "username": receiver_username,
                    "receiver_name": receiver_name,
                    "title": title,
                    "content": content,
                    "reply_to": reply_to,
                    "is_read": False,
                    "reactions": {}
                }
            })

        # 動作四之四：標記對話已讀（跨裝置同步）
        elif action == "markThreadRead":
            current_user = str(params.get('username', '')).strip()
            partner = str(params.get('partner', '')).strip()
            system_sender = params.get('system_sender', None)

            if not current_user:
                return jsonify({"status": "fail", "message": "缺少使用者帳號。"})

            if system_sender is not None:
                cursor.execute("""
                    UPDATE private_messages
                    SET is_read = 1
                    WHERE username = ? AND (sender_username IS NULL OR sender_username = '') AND sender = ? AND is_read = 0
                """, (current_user, str(system_sender)))
            elif partner:
                cursor.execute("""
                    UPDATE private_messages
                    SET is_read = 1
                    WHERE username = ? AND sender_username = ? AND is_read = 0
                """, (current_user, partner))
            else:
                return jsonify({"status": "fail", "message": "缺少對話對象資訊。"})

            updated = cursor.rowcount
            conn.commit()
            return jsonify({"status": "success", "updated": updated})

        # 動作四之五：切換訊息表情回應 (Emoji Reactions)
        elif action == "toggleReaction":
            msg_id = params.get('id')
            current_user = str(params.get('username', '')).strip()
            emoji = str(params.get('emoji', '')).strip()

            if not msg_id or not current_user or emoji not in ALLOWED_REACTIONS:
                return jsonify({"status": "fail", "message": "無效的表情回應請求。"})

            cursor.execute("SELECT id, username, sender_username, reactions FROM private_messages WHERE id = ?", (msg_id,))
            row = cursor.fetchone()
            if not row:
                return jsonify({"status": "fail", "message": "找不到該則訊息。"})
            if not can_user_view_message(row, current_user):
                return jsonify({"status": "fail", "message": "無權限對此訊息進行回應。"})

            reactions = parse_reactions(row['reactions'])
            users = reactions.get(emoji, [])
            if current_user in users:
                users = [u for u in users if u != current_user]
            else:
                users.append(current_user)

            if users:
                reactions[emoji] = users
            elif emoji in reactions:
                del reactions[emoji]

            cursor.execute("UPDATE private_messages SET reactions = ? WHERE id = ?", (json.dumps(reactions, ensure_ascii=False), msg_id))
            conn.commit()
            return jsonify({"status": "success", "reactions": reactions})

        # 動作四之六：收回自己發送的訊息
        elif action == "deleteOwnMessage":
            msg_id = params.get('id')
            current_user = str(params.get('username', '')).strip()
            if not msg_id or not current_user:
                return jsonify({"status": "fail", "message": "缺少必要參數。"})

            cursor.execute("SELECT id, sender_username FROM private_messages WHERE id = ?", (msg_id,))
            target = cursor.fetchone()
            if not target:
                return jsonify({"status": "fail", "message": "找不到該則訊息。"})
            if str(target['sender_username'] or '').strip() != current_user:
                return jsonify({"status": "fail", "message": "您只能收回自己發送的訊息。"})

            cursor.execute("DELETE FROM private_messages WHERE id = ? AND sender_username = ?", (msg_id, current_user))
            conn.commit()
            return jsonify({"status": "success", "message": "已收回訊息。"})

        # 動作六：接收前端提交的問題回報
        elif action == "submitReport":
            content = params.get('content', '').strip()
            if not content: 
                return jsonify({"status": "fail", "message": "回報內容不能為空！"})
            timestamp = datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
            cursor.execute(
                "INSERT INTO reports (timestamp, username, nickname, report_type, content) VALUES (?, ?, ?, ?, ?)",
                (timestamp, params.get('username'), params.get('nickname'), params.get('type'), content)
            )
            conn.commit()
            return jsonify({"status": "success", "message": "問題已成功送出！謝謝您的回報。"})

        # 動作八：抓取課程網站資源
        elif action == "getCourseResources":
            cursor.execute("SELECT id, category, name, description, url, icon FROM course_resources ORDER BY id DESC")
            rows = cursor.fetchall()
            res_list = [{
                "id": r['id'], "category": r['category'], "name": r['name'], 
                "description": r['description'] if r['description'] else "點擊下方按鈕前往該網站學習。",
                "url": r['url'], "icon": r['icon'] if r['icon'] else "fa-book"
            } for r in rows]
            return jsonify({"status": "success", "data": res_list})

        # ==========================================
        # 👑 管理員後台專用 API 動作
        # ==========================================
        
        # 👑 讀取特定資料表全表內容
        elif action == "adminFetchTable":
            table = params.get('table')
            if table not in ["announcements", "private_messages", "course_resources", "reports", "users"]:
                return jsonify({"status": "fail", "message": "不合法的資料表請求"})
            
            if table == "users":
                cursor.execute("SELECT username, password, nickname, is_first_login, email FROM users ORDER BY username ASC")
            else:
                cursor.execute(f"SELECT * FROM {table} ORDER BY id DESC")
                
            rows = cursor.fetchall()
            data_list = [dict(r) for r in rows]
            return jsonify({"status": "success", "data": data_list})

        # 👑 新增或更新資料庫項目
        elif action == "adminSaveItem":
            table = params.get('table')
            item_id = params.get('id')
            data = params.get('data', {})

            if table == "announcements":
                if item_id:
                    cursor.execute("UPDATE announcements SET date=?, author=?, title=?, content=? WHERE id=?", 
                                   (data.get('date'), data.get('author'), data.get('title'), data.get('content'), item_id))
                else:
                    cursor.execute("INSERT INTO announcements (date, author, title, content) VALUES (?, ?, ?, ?)", 
                                   (data.get('date'), data.get('author'), data.get('title'), data.get('content')))
            
            elif table == "private_messages":
                if item_id:
                    if 'sender_username' in data:
                        cursor.execute("UPDATE private_messages SET date=?, sender=?, sender_username=?, username=?, title=?, content=? WHERE id=?", 
                                       (data.get('date'), data.get('sender'), data.get('sender_username', ''), data.get('username'), data.get('title'), data.get('content'), item_id))
                    else:
                        cursor.execute("UPDATE private_messages SET date=?, sender=?, username=?, title=?, content=? WHERE id=?", 
                                       (data.get('date'), data.get('sender'), data.get('username'), data.get('title'), data.get('content'), item_id))
                else:
                    now_str = datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
                    cursor.execute("INSERT INTO private_messages (date, sender, username, title, content, sender_username, created_at, is_read, reactions) VALUES (?, ?, ?, ?, ?, ?, ?, 0, '{}')", 
                                   (data.get('date'), data.get('sender'), data.get('username'), data.get('title'), data.get('content'), data.get('sender_username', ''), data.get('created_at', now_str)))
            
            elif table == "course_resources":
                if item_id:
                    cursor.execute("UPDATE course_resources SET category=?, name=?, description=?, url=?, icon=? WHERE id=?", 
                                   (data.get('category'), data.get('name'), data.get('description'), data.get('url'), data.get('icon'), item_id))
                else:
                    cursor.execute("INSERT INTO course_resources (category, name, description, url, icon) VALUES (?, ?, ?, ?, ?)", 
                                   (data.get('category'), data.get('name'), data.get('description'), data.get('url'), data.get('icon')))
            
            elif table == "reports":
                cursor.execute("UPDATE reports SET status=? WHERE id=?", (data.get('status'), item_id))

            elif table == "users":
                if item_id:
                    cursor.execute("UPDATE users SET password=?, nickname=?, is_first_login=?, email=? WHERE username=?",
                                   (data.get('password'), data.get('nickname'), data.get('is_first_login'), data.get('email'), item_id))
                else:
                    cursor.execute("INSERT OR REPLACE INTO users (username, password, nickname, is_first_login, email) VALUES (?, ?, ?, ?, ?)",
                                   (data.get('username'), data.get('password'), data.get('nickname'), data.get('is_first_login'), data.get('email')))

            conn.commit()
            return jsonify({"status": "success", "message": "資料儲存成功！"})

        # 👑 CSV 批量發布個人私訊
        elif action == "adminBatchPrivateMessages":
            messages_list = params.get('messages', [])
            if not messages_list:
                return jsonify({"status": "fail", "message": "發布失敗：未偵測到任何有效的訊息數據。"})
            
            success_count = 0
            for msg in messages_list:
                date_val = msg.get('date', '').strip()
                sender_val = msg.get('sender', '').strip()
                username_val = str(msg.get('username', '')).strip()
                title_val = msg.get('title', '').strip()
                content_val = msg.get('content', '').strip()
                
                if username_val and title_val and content_val:
                    cursor.execute(
                        "INSERT INTO private_messages (date, sender, username, title, content) VALUES (?, ?, ?, ?, ?)",
                        (date_val, sender_val, username_val, title_val, content_val)
                    )
                    success_count += 1
            
            conn.commit()
            return jsonify({"status": "success", "message": f"批量發布成功！共計寫入 {success_count} 筆個人私訊。"})

        # 👑 單筆刪除資料庫項目 (包含防呆驗證)
        elif action == "adminDeleteItem":
            table = params.get('table')
            item_id = params.get('id')
            delete_password = str(params.get('deletePassword', '')).strip()
            
            if delete_password != ADMIN_DELETE_PASSWORD:
                return jsonify({"status": "fail", "message": "拒絕刪除！防呆密碼輸入錯誤。"})

            if table == "users":
                cursor.execute("SELECT COUNT(*) as count FROM users WHERE CAST(username AS INTEGER) >= 493028")
                admin_count = cursor.fetchone()['count']
                try:
                    if int(item_id) >= 493028 and admin_count <= 1:
                        return jsonify({"status": "fail", "message": "刪除失敗！系統必須保留至少一位管理員。"})
                except ValueError:
                    pass
                
                cursor.execute("DELETE FROM users WHERE username = ?", (item_id,))
                conn.commit()
                return jsonify({"status": "success", "message": f"帳號 {item_id} 已從系統中永久刪除。"})
                
            elif table in ["announcements", "private_messages", "course_resources", "reports"]:
                cursor.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
                conn.commit()
                return jsonify({"status": "success", "message": f"該筆資料已成功從 [{table}] 資料表中刪除。"})
            else:
                return jsonify({"status": "fail", "message": "不支援的資料表刪除請求。"})

        # 👑 新增功能：批量（選取）刪除資料庫項目
        elif action == "adminBatchDeleteItems":
            table = params.get('table')
            ids_list = params.get('ids', [])
            delete_password = str(params.get('deletePassword', '')).strip()
            
            if delete_password != ADMIN_DELETE_PASSWORD:
                return jsonify({"status": "fail", "message": "拒絕批量刪除！防呆密碼輸入錯誤。"})
                
            if not ids_list:
                return jsonify({"status": "fail", "message": "未選擇任何項目。"})

            if table == "users":
                # 檢查若全數刪除後是否還剩餘管理員帳號（防呆）
                placeholders = ', '.join(['?'] * len(ids_list))
                
                # 計算即將被刪除的管理員數量
                cursor.execute(f"SELECT COUNT(*) as count FROM users WHERE username IN ({placeholders}) AND CAST(username AS INTEGER) >= 493028", ids_list)
                to_delete_admin_count = cursor.fetchone()['count']
                
                # 計算系統中總共的管理員數量
                cursor.execute("SELECT COUNT(*) as count FROM users WHERE CAST(username AS INTEGER) >= 493028")
                total_admin_count = cursor.fetchone()['count']
                
                if total_admin_count - to_delete_admin_count < 1:
                    return jsonify({"status": "fail", "message": "刪除失敗！系統必須保留至少一位管理員，不能將其全數刪除。"})
                
                cursor.execute(f"DELETE FROM users WHERE username IN ({placeholders})", ids_list)
                conn.commit()
                return jsonify({"status": "success", "message": f"已成功批量刪除 {len(ids_list)} 筆帳號資料。"})
                
            elif table in ["announcements", "private_messages", "course_resources", "reports"]:
                placeholders = ', '.join(['?'] * len(ids_list))
                cursor.execute(f"DELETE FROM {table} WHERE id IN ({placeholders})", ids_list)
                conn.commit()
                return jsonify({"status": "success", "message": f"已成功從 [{table}] 批量刪除 {len(ids_list)} 筆項目。"})
            else:
                return jsonify({"status": "fail", "message": "不支援的資料表刪除請求。"})

        # ==========================================
        # 🔐 忘記密碼與重設邏輯
        # ==========================================
        elif action == "sendResetCode":
            username = str(params.get('username')).strip()
            cursor.execute("SELECT email FROM users WHERE username = ?", (username,))
            user = cursor.fetchone()
            if not user: return jsonify({"status": "fail", "message": "找不到該帳號。"})
            user_email = user['email']
            if not user_email or "@" not in user_email: return jsonify({"status": "fail", "message": "無綁定有效信箱。"})
            code = str(random.randint(100000, 999999))
            RESET_CODES[username] = {"code": code, "expire": datetime.datetime.now() + datetime.timedelta(minutes=10)}
            try:
                msg = MIMEText(f"驗證碼為： {code}", 'plain', 'utf-8')
                msg['Subject'] = "【高二智系統】密碼重設"
                msg['From'] = SMTP_USER; msg['To'] = user_email
                server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT); server.starttls()
                server.login(SMTP_USER, SMTP_PASSWORD); server.sendmail(SMTP_USER, [user_email], msg.as_string()); server.quit()
                return jsonify({"status": "success", "message": "驗證碼已寄出！", "maskedEmail": user_email.split("@")[0][:2]+"***@"+user_email.split("@")[1]})
            except Exception as e: return jsonify({"status": "fail", "message": str(e)})

        elif action == "resetPassword":
            username = str(params.get('username')).strip()
            input_code = str(params.get('code')).strip()
            new_password = str(params.get('newPassword')).strip()
            saved = RESET_CODES.get(username)
            if not saved or datetime.datetime.now() > saved["expire"]: return jsonify({"status": "fail", "message": "驗證碼過期。"})
            if saved["code"] != input_code: return jsonify({"status": "fail", "message": "驗證碼錯誤。"})
            cursor.execute("UPDATE users SET password = ? WHERE username = ?", (new_password, username))
            conn.commit()
            return jsonify({"status": "success", "message": "密碼重設成功！"})

        return jsonify({"status": "fail", "message": f"不支援的操作：{action}"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
    finally:
        if conn is not None:
            conn.close()

if __name__ == '__main__':
    with get_db_connection() as _init_conn:
        ensure_schema(_init_conn)
    app.run(host='0.0.0.0', port=5000)