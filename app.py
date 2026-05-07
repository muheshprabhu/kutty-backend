"""
KUTTY - Personal Life Tracker
Flask Backend with MongoDB
"""

import os
import csv
import io
import json
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, send_from_directory, Response
from flask_cors import CORS
from pymongo import MongoClient, DESCENDING
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError
from bson import ObjectId
from bson.json_util import dumps
import certifi

app = Flask(__name__, static_folder="static", static_url_path="")
CORS(app)

# ─── MongoDB Connection ───────────────────────────────────────────────────────
MONGODB_URI = os.environ.get(
    "MONGODB_URI",
    "mongodb://localhost:27017/kutty"   # fallback for local dev
)

try:
    client = MongoClient(
        MONGODB_URI,
        serverSelectionTimeoutMS=5000,
        tlsCAFile=certifi.where() if "mongodb+srv" in MONGODB_URI else None
    )
    client.admin.command("ping")
    db = client["kutty"]
    entries_col = db["entries"]
    # Create indexes
    entries_col.create_index("date", unique=True)
    entries_col.create_index([("date", DESCENDING)])
    print("✅ MongoDB connected successfully")
    DB_CONNECTED = True
except (ConnectionFailure, ServerSelectionTimeoutError, Exception) as e:
    print(f"⚠️  MongoDB connection failed: {e}")
    print("⚠️  Running with in-memory fallback storage")
    DB_CONNECTED = False
    db = None
    entries_col = None

# ─── In-memory fallback ───────────────────────────────────────────────────────
MEMORY_STORE = []

def gen_id():
    import random, string
    return ''.join(random.choices(string.hexdigits[:16], k=24))

# ─── Helpers ─────────────────────────────────────────────────────────────────
class JSONEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, ObjectId):
            return str(obj)
        if isinstance(obj, datetime):
            return obj.isoformat()
        return super().default(obj)

app.json_encoder = JSONEncoder

def serialize_entry(entry):
    if entry is None:
        return None
    entry = dict(entry)
    if "_id" in entry:
        entry["_id"] = str(entry["_id"])
    return entry

def calc_total(expense):
    if not expense:
        return 0
    return sum(float(v or 0) for v in expense.values())

def compute_grade_expense(total):
    if total < 10000:
        return {"grade": "A", "label": "Good", "desc": "Controlled spending"}
    elif total < 20000:
        return {"grade": "B", "label": "Fair", "desc": "Moderate spending"}
    elif total < 35000:
        return {"grade": "C", "label": "Fair", "desc": "Above average"}
    else:
        return {"grade": "D", "label": "Bad", "desc": "Overspending"}

def compute_grade_food(entries):
    if not entries:
        return {"grade": "A", "label": "Good", "desc": "No data yet"}
    healthy = sum(1 for e in entries if e.get("food_type") == "healthy")
    ratio = healthy / len(entries)
    if ratio >= 0.7:
        return {"grade": "A", "label": "Good", "desc": "Mostly healthy"}
    elif ratio >= 0.5:
        return {"grade": "B", "label": "Fair", "desc": "Balanced diet"}
    elif ratio >= 0.3:
        return {"grade": "C", "label": "Fair", "desc": "Needs improvement"}
    return {"grade": "D", "label": "Bad", "desc": "Mostly unhealthy"}

def compute_grade_routine(entries):
    if not entries:
        return {"grade": "A", "label": "Good", "desc": "No data yet"}
    score = 0
    for e in entries:
        r = e.get("routine", {}) or {}
        if 7 <= float(r.get("sleep_hours") or 0) <= 9: score += 1
        if float(r.get("work_hours") or 0) >= 6: score += 1
        if float(r.get("phone_usage") or 99) <= 3: score += 1
    ratio = score / (len(entries) * 3)
    if ratio >= 0.7:
        return {"grade": "A", "label": "Great", "desc": "Productive routine"}
    elif ratio >= 0.5:
        return {"grade": "B", "label": "Good", "desc": "Mostly on track"}
    elif ratio >= 0.3:
        return {"grade": "C", "label": "Fair", "desc": "Room to improve"}
    return {"grade": "D", "label": "Poor", "desc": "Needs attention"}

# ─── DB Abstraction ───────────────────────────────────────────────────────────
def db_find_all(sort_key="date", sort_dir=-1):
    if DB_CONNECTED:
        return [serialize_entry(e) for e in entries_col.find().sort(sort_key, sort_dir)]
    return sorted(MEMORY_STORE, key=lambda x: x.get("date",""), reverse=(sort_dir==-1))

def db_find_by_date(date_str):
    if DB_CONNECTED:
        return serialize_entry(entries_col.find_one({"date": date_str}))
    return next((e for e in MEMORY_STORE if e.get("date") == date_str), None)

def db_find_by_id(entry_id):
    if DB_CONNECTED:
        try:
            return serialize_entry(entries_col.find_one({"_id": ObjectId(entry_id)}))
        except:
            return None
    return next((e for e in MEMORY_STORE if e.get("_id") == entry_id), None)

def db_find_month(year, month):
    prefix = f"{year}-{str(month).zfill(2)}-"
    if DB_CONNECTED:
        return [serialize_entry(e) for e in entries_col.find({"date": {"$regex": f"^{prefix}"}})]
    return [e for e in MEMORY_STORE if e.get("date","").startswith(prefix)]

def db_upsert(entry):
    """Insert or update by date"""
    if DB_CONNECTED:
        result = entries_col.find_one_and_update(
            {"date": entry["date"]},
            {"$set": entry},
            upsert=True,
            return_document=True
        )
        return serialize_entry(result)
    else:
        existing = next((e for e in MEMORY_STORE if e.get("date") == entry["date"]), None)
        if existing:
            existing.update(entry)
            return existing
        else:
            entry["_id"] = gen_id()
            MEMORY_STORE.append(entry)
            return entry

def db_delete(entry_id):
    if DB_CONNECTED:
        try:
            result = entries_col.delete_one({"_id": ObjectId(entry_id)})
            return result.deleted_count > 0
        except:
            return False
    global MEMORY_STORE
    before = len(MEMORY_STORE)
    MEMORY_STORE = [e for e in MEMORY_STORE if e.get("_id") != entry_id]
    return len(MEMORY_STORE) < before

def db_delete_all():
    if DB_CONNECTED:
        entries_col.delete_many({})
    else:
        MEMORY_STORE.clear()

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("static", "index.html")

@app.route("/api/health")
def health():
    return jsonify({
        "status": "ok",
        "db_connected": DB_CONNECTED,
        "db_type": "MongoDB" if DB_CONNECTED else "In-Memory",
        "timestamp": datetime.utcnow().isoformat()
    })

# GET all entries
@app.route("/api/entries", methods=["GET"])
def get_entries():
    try:
        entries = db_find_all()
        return jsonify({"success": True, "data": entries, "count": len(entries)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# POST create/update entry
@app.route("/api/entries", methods=["POST"])
def create_entry():
    try:
        body = request.get_json()
        if not body:
            return jsonify({"success": False, "error": "No data provided"}), 400

        date_str = body.get("date")
        if not date_str:
            return jsonify({"success": False, "error": "date is required"}), 400

        entry = {
            "date": date_str,
            "expense": {
                "food":     float(body.get("expense", {}).get("food") or 0),
                "travel":   float(body.get("expense", {}).get("travel") or 0),
                "shopping": float(body.get("expense", {}).get("shopping") or 0),
                "others":   float(body.get("expense", {}).get("others") or 0),
            },
            "food_type": body.get("food_type", "healthy"),
            "routine": {
                "wake_up_time": body.get("routine", {}).get("wake_up_time", "06:00"),
                "ready_time":   float(body.get("routine", {}).get("ready_time") or 0),
                "work_hours":   float(body.get("routine", {}).get("work_hours") or 0),
                "eating_time":  float(body.get("routine", {}).get("eating_time") or 0),
                "room_work":    float(body.get("routine", {}).get("room_work") or 0),
                "phone_usage":  float(body.get("routine", {}).get("phone_usage") or 0),
                "sleep_hours":  float(body.get("routine", {}).get("sleep_hours") or 0),
            },
            "updated_at": datetime.utcnow().isoformat()
        }

        saved = db_upsert(entry)
        return jsonify({"success": True, "data": saved, "message": "Entry saved"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# GET single entry by ID
@app.route("/api/entries/<entry_id>", methods=["GET"])
def get_entry(entry_id):
    try:
        entry = db_find_by_id(entry_id)
        if not entry:
            return jsonify({"success": False, "error": "Entry not found"}), 404
        return jsonify({"success": True, "data": entry})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# PUT update entry
@app.route("/api/entries/<entry_id>", methods=["PUT"])
def update_entry(entry_id):
    try:
        body = request.get_json()
        existing = db_find_by_id(entry_id)
        if not existing:
            return jsonify({"success": False, "error": "Entry not found"}), 404
        body["date"] = existing["date"]
        saved = db_upsert(body)
        return jsonify({"success": True, "data": saved, "message": "Entry updated"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# DELETE entry
@app.route("/api/entries/<entry_id>", methods=["DELETE"])
def delete_entry(entry_id):
    try:
        deleted = db_delete(entry_id)
        if not deleted:
            return jsonify({"success": False, "error": "Entry not found"}), 404
        return jsonify({"success": True, "message": "Entry deleted"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# GET entry by date
@app.route("/api/entries/date/<date_str>", methods=["GET"])
def get_by_date(date_str):
    try:
        entry = db_find_by_date(date_str)
        return jsonify({"success": True, "data": entry})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# GET monthly analytics
@app.route("/api/analytics", methods=["GET"])
def get_analytics():
    try:
        year  = int(request.args.get("year",  datetime.utcnow().year))
        month = int(request.args.get("month", datetime.utcnow().month))
        entries = db_find_month(year, month)

        # Expense totals
        by_cat = {"food": 0, "travel": 0, "shopping": 0, "others": 0}
        total_expense = 0
        for e in entries:
            exp = e.get("expense", {}) or {}
            for k in by_cat:
                val = float(exp.get(k) or 0)
                by_cat[k] += val
                total_expense += val

        # Food counts
        food_counts = {"healthy": 0, "moderate": 0, "unhealthy": 0}
        for e in entries:
            ft = e.get("food_type")
            if ft in food_counts:
                food_counts[ft] += 1

        # Routine averages
        routine_fields = ["ready_time","work_hours","eating_time","room_work","phone_usage","sleep_hours"]
        routine_avgs = {}
        for f in routine_fields:
            vals = [float((e.get("routine") or {}).get(f) or 0) for e in entries if (e.get("routine") or {}).get(f)]
            routine_avgs[f] = round(sum(vals)/len(vals), 1) if vals else 0

        # Daily totals (for chart)
        import calendar
        days_in_month = calendar.monthrange(year, month)[1]
        daily = []
        for d in range(1, days_in_month+1):
            ds = f"{year}-{str(month).zfill(2)}-{str(d).zfill(2)}"
            e = next((x for x in entries if x.get("date") == ds), None)
            t = calc_total(e.get("expense", {})) if e else 0
            daily.append({"day": d, "date": ds, "total": t})

        # Grades
        exp_grade   = compute_grade_expense(total_expense)
        food_grade  = compute_grade_food(entries)
        rtn_grade   = compute_grade_routine(entries)

        # Health score
        healthy_ratio = (food_counts["healthy"] / len(entries) * 100) if entries else 0

        return jsonify({
            "success": True,
            "data": {
                "month": month, "year": year,
                "entry_count": len(entries),
                "total_expense": round(total_expense, 2),
                "by_category": by_cat,
                "food_counts": food_counts,
                "health_score": round(healthy_ratio, 1),
                "routine_averages": routine_avgs,
                "daily_totals": daily,
                "grades": {
                    "expense": exp_grade,
                    "food":    food_grade,
                    "routine": rtn_grade,
                }
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# GET weekly insights
@app.route("/api/insights/weekly", methods=["GET"])
def weekly_insights():
    try:
        today = datetime.utcnow()
        week_ago = today - timedelta(days=7)
        all_entries = db_find_all()
        week_entries = [
            e for e in all_entries
            if e.get("date") and datetime.fromisoformat(e["date"]) >= week_ago
        ]
        total_spend = sum(calc_total(e.get("expense", {})) for e in week_entries)
        healthy_days = sum(1 for e in week_entries if e.get("food_type") == "healthy")
        sleep_vals = [float((e.get("routine") or {}).get("sleep_hours") or 0) for e in week_entries if (e.get("routine") or {}).get("sleep_hours")]
        avg_sleep = round(sum(sleep_vals)/len(sleep_vals), 1) if sleep_vals else 0
        return jsonify({
            "success": True,
            "data": {
                "days_logged": len(week_entries),
                "total_spend": round(total_spend, 2),
                "daily_avg": round(total_spend / len(week_entries), 2) if week_entries else 0,
                "healthy_days": healthy_days,
                "avg_sleep": avg_sleep,
            }
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# GET export CSV
@app.route("/api/export/csv", methods=["GET"])
def export_csv():
    try:
        year  = request.args.get("year")
        month = request.args.get("month")
        if year and month:
            entries = db_find_month(int(year), int(month))
        else:
            entries = db_find_all(sort_dir=1)

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Date","Food(₹)","Travel(₹)","Shopping(₹)","Others(₹)","Total(₹)",
            "Food Type","Wake Up","Ready(min)","Work(h)","Eating(min)","RoomWork(min)","Phone(h)","Sleep(h)"
        ])
        for e in entries:
            exp = e.get("expense", {}) or {}
            rtn = e.get("routine", {}) or {}
            total = calc_total(exp)
            writer.writerow([
                e.get("date",""),
                exp.get("food",0), exp.get("travel",0), exp.get("shopping",0), exp.get("others",0),
                round(total,2),
                e.get("food_type",""),
                rtn.get("wake_up_time",""), rtn.get("ready_time",0), rtn.get("work_hours",0),
                rtn.get("eating_time",0), rtn.get("room_work",0), rtn.get("phone_usage",0), rtn.get("sleep_hours",0)
            ])
        output.seek(0)
        filename = f"kutty_{year or 'all'}_{month or 'entries'}.csv"
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# POST seed sample data
@app.route("/api/seed", methods=["POST"])
def seed_data():
    try:
        import random
        db_delete_all()
        today = datetime.utcnow()
        inserted = 0
        for i in range(30, 0, -1):
            d = today - timedelta(days=i)
            if random.random() > 0.2:
                entry = {
                    "date": d.strftime("%Y-%m-%d"),
                    "expense": {
                        "food":     round(random.uniform(100, 600), 2),
                        "travel":   round(random.uniform(0, 400), 2) if random.random()>0.3 else 0,
                        "shopping": round(random.uniform(0, 2000), 2) if random.random()>0.6 else 0,
                        "others":   round(random.uniform(0, 500), 2) if random.random()>0.7 else 0,
                    },
                    "food_type": random.choice(["healthy","healthy","moderate","unhealthy"]),
                    "routine": {
                        "wake_up_time": f"0{random.randint(5,7)}:{random.choice(['00','30'])}",
                        "ready_time":   random.randint(15,60),
                        "work_hours":   random.randint(4,10),
                        "eating_time":  random.randint(30,90),
                        "room_work":    random.randint(10,60),
                        "phone_usage":  round(random.uniform(1,6), 1),
                        "sleep_hours":  round(random.uniform(5,9), 1),
                    },
                    "updated_at": datetime.utcnow().isoformat()
                }
                db_upsert(entry)
                inserted += 1
        return jsonify({"success": True, "message": f"Seeded {inserted} entries"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    debug = os.environ.get("FLASK_ENV") == "development"
    print(f"🚀 KUTTY starting on port {port}")
    app.run(host="0.0.0.0", port=port, debug=debug)
