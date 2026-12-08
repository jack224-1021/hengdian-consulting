#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
恒典採購網近 2 年大數據自動同步腳本
功能：
1. 增量抓取近 2 年工程／勞務／財物決標標案與預算、決標金額、投標廠商。
2. 儲存至 Google Drive 共用資料夾（G:\我的雲端硬碟\antigravity\hengdian-website\data\pcc_2yr.json）。
3. 自動 git commit & push 至 GitHub Pages，讓電腦與手機版 radar.html 免登入 0.5 秒秒開讀取。
"""

import argparse
import datetime
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://pcc-api.openfun.app/api"
DEFAULT_REPO_DIR = os.path.dirname(os.path.abspath(__file__))
GDRIVE_DATA_FOLDER_ID = "1N9EtLib2aYWkr4x7F5ziBa1YwyetT2xg"

CORE_BIGDATA_KEYWORDS = (
    "出流管制",
    "水土保持",
    "水保",
    "設計監造",
    "委託設計",
    "委託監造",
    "規劃設計",
    "排水",
    "水利",
    "滯洪池",
    "護岸",
    "顧問",
    "測量",
    "測繪",
    "審查",
    "技術服務",
)
DEFAULT_KEYWORDS = [
    "出流管制",
    "水土保持",
    "委託設計監造",
    "排水工程",
    "水利工程",
    "滯洪池",
    "護岸",
    "區域排水",
]

HEADERS = {
    "User-Agent": "Hengdian-PCC-Sync/1.1 (+https://jack224-1021.github.io/hengdian-consulting/)"
}

RADAR_PRIORITY_KEYWORDS = (
    "出流管制",
    "水土保持",
    "設計監造",
    "委託",
    "排水",
    "水利",
    "滯洪池",
    "護岸",
    "顧問",
    "勞務",
)


class RateLimitError(Exception):
    """Raised when PCC API continues returning HTTP 429 after all retries."""


def load_api_token(repo_dir: str, cli_token: str = "") -> str:
    if cli_token and cli_token.strip():
        return cli_token.strip()
    env_tok = os.environ.get("OPENFUN_API_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tok_file = os.path.join(repo_dir, ".openfun_token")
    if os.path.exists(tok_file):
        try:
            with open(tok_file, "r", encoding="utf-8") as f:
                val = f.read().strip()
            if val:
                return val
        except Exception:
            pass
    return ""


def build_headers(token: str = "") -> dict:
    h = dict(HEADERS)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def fetch_json(
    url: str,
    timeout: int = 20,
    max_retries: int = 4,
    base_backoff: float = 6.0,
    token: str = "",
) -> dict:
    req = urllib.request.Request(url, headers=build_headers(token))
    for attempt in range(1, max_retries + 2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt > max_retries:
                    raise RateLimitError(f"HTTP 429: Too Many Requests ({url})") from e
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait_sec = None
                if retry_after:
                    try:
                        wait_sec = float(retry_after)
                    except ValueError:
                        wait_sec = None
                if wait_sec is None:
                    # ~6s, 15s, 35s, 60s with small jitter
                    schedule = [base_backoff, base_backoff * 2.5, base_backoff * 5.8, 60.0]
                    idx = min(attempt - 1, len(schedule) - 1)
                    wait_sec = min(60.0, schedule[idx] + random.uniform(0.3, 1.5))
                print(
                    f"  [429 限流] 等待 {wait_sec:.1f}s 後重試 ({attempt}/{max_retries})...",
                    flush=True,
                )
                time.sleep(wait_sec)
                continue
            if 500 <= e.code < 600 and attempt <= 3:
                wait_sec = [2.0, 5.0, 12.0][min(attempt - 1, 2)]
                print(f"  [HTTP {e.code}] 等待 {wait_sec:.1f}s 後重試...", flush=True)
                time.sleep(wait_sec)
                continue
            raise
        except RateLimitError:
            raise
        except Exception:
            if attempt <= 3:
                wait_sec = [2.0, 5.0, 12.0][min(attempt - 1, 2)]
                time.sleep(wait_sec)
                continue
            raise
    return {}


def parse_detail_fields(detail: dict) -> dict:
    if not isinstance(detail, dict):
        return {}
    amount = ""
    budget = ""
    floor_price = ""
    award_date = ""
    vendor_phone = ""
    vendor_addr = ""
    vendor_email = ""
    unit_contact = ""
    unit_phone = ""
    pcc_url = str(detail.get("url") or "")

    entries = list(detail.items())
    winning_prefix = ""
    for k, v in entries:
        val = str(v or "").strip()
        if "是否得標" in k and "是" in val:
            winning_prefix = re.sub(r":是否得標.*$", "", k)
            break

    bidder_prefixes = set()
    winner_names = []
    win_prefixes = set()

    for k, v in entries:
        val = str(v or "").strip()
        m_bid = re.match(r"^(投標廠商:投標廠商\d+)", k)
        if m_bid:
            bidder_prefixes.add(m_bid.group(1))
        if not val:
            continue
        if not amount and "總決標金額" in k:
            amount = val
        if not budget and ("預算金額" in k or "採購金額" in k):
            if "公開" not in k and re.search(r"\d", val):
                budget = val
        if not floor_price and "底價金額" in k and re.search(r"\d", val):
            floor_price = val
        if not award_date and "決標日期" in k:
            award_date = val
        if not unit_contact and "聯絡人" in k:
            unit_contact = val
        if not unit_phone and "機關資料" in k and "聯絡電話" in k:
            unit_phone = val
        if winning_prefix and k.startswith(winning_prefix):
            if not vendor_phone and "廠商電話" in k:
                vendor_phone = val
            if not vendor_addr and "廠商地址" in k:
                vendor_addr = val
        if "是否得標" in k and "是" in val:
            win_prefixes.add(re.sub(r":是否得標.*$", "", k))
        if "得標廠商" in k and "未得標" not in k and k.endswith(":得標廠商") and val:
            winner_names.append(val)

    for k, v in entries:
        val = str(v or "").strip()
        if not val:
            continue
        for pref in win_prefixes:
            if k == f"{pref}:廠商名稱":
                winner_names.append(val)
        if not amount and "決標金額" in k and "原契約" not in k:
            amount = val
        if not vendor_phone and "廠商電話" in k:
            vendor_phone = val
        if not vendor_addr and "廠商地址" in k:
            vendor_addr = val
        if not vendor_email and "機關資料" not in k and ("電子郵件" in k or "email" in k.lower()):
            m_em = re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", val)
            if m_em:
                vendor_email = m_em.group(0)

    return {
        "amount": amount,
        "budget": budget,
        "floorPrice": floor_price,
        "bidderCount": len(bidder_prefixes),
        "awardDate": award_date,
        "vendorPhone": vendor_phone,
        "vendorAddr": vendor_addr,
        "vendorEmail": vendor_email,
        "unitContact": unit_contact,
        "unitPhone": unit_phone,
        "pccUrl": pcc_url,
        "winnerNames": list(dict.fromkeys(winner_names)),
    }


def _parse_money_int(val) -> int | None:
    if isinstance(val, (int, float)) and val > 0:
        return int(round(val))
    digits = re.sub(r"[^\d]", "", str(val or ""))
    return int(digits) if digits and int(digits) > 0 else None


def is_deadline_expired(deadline_str: str) -> bool:
    if not deadline_str:
        return False
    m = re.search(r"(\d{3})/(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", str(deadline_str))
    if not m:
        return False
    y = int(m.group(1)) + 1911
    mo = int(m.group(2))
    d = int(m.group(3))
    hh = int(m.group(4)) if m.group(4) else 17
    mm = int(m.group(5)) if m.group(5) else 0
    try:
        dt = datetime.datetime(y, mo, d, hh, mm, 0)
        return dt < datetime.datetime.now()
    except ValueError:
        return False


def encode_compact_award_tuple(rec: dict) -> list:
    """將單筆決標公告壓縮為 12 欄陣列 (tuple_v1)，節省 60% 空間。"""
    brief = rec.get("brief") or {}
    comp = brief.get("companies") or {}
    names = comp.get("names") or []
    ids = comp.get("ids") or []
    nk = comp.get("name_key") or {}
    winners = [
        n for n in names
        if any("得標廠商" in str(pt) and "未得標" not in str(pt) for pt in (nk.get(n) or []))
    ]
    return [
        str(rec.get("date") or ""),
        str(rec.get("unit_id") or ""),
        str(rec.get("unit_name") or ""),
        str(rec.get("dept_name") or ""),
        str(rec.get("job_number") or ""),
        str(brief.get("title") or ""),
        rec.get("award_amount"),
        rec.get("budget_amount"),
        names,
        ids,
        winners,
        str(brief.get("category") or ""),
    ]


def decode_compact_award_tuple(tup: list) -> dict:
    """將 tuple_v1 還原為標準 record 結構以供 records_map 統一合併。"""
    names = tup[8] if len(tup) > 8 and isinstance(tup[8], list) else []
    ids = tup[9] if len(tup) > 9 and isinstance(tup[9], list) else []
    winners = set(tup[10] if len(tup) > 10 and isinstance(tup[10], list) else [])
    cat = tup[11] if len(tup) > 11 else ""
    name_key = {n: ["得標廠商"] for n in names if n in winners}
    return {
        "date": tup[0] or "",
        "unit_id": tup[1] or "",
        "unit_name": tup[2] or "",
        "dept_name": tup[3] or "",
        "job_number": tup[4] or "",
        "award_amount": tup[6],
        "budget_amount": tup[7],
        "brief": {
            "type": "決標公告",
            "title": tup[5] or "",
            "category": cat or "",
            "companies": {
                "names": names,
                "ids": ids,
                "name_key": name_key,
            },
        },
    }


def date_to_quarter(ymd: str) -> str:
    s = str(ymd or "")
    if len(s) < 6 or not s[:6].isdigit():
        return "unknown"
    y = s[:4]
    m = int(s[4:6])
    q = (m - 1) // 3 + 1
    return f"{y}Q{q}"


def save_2yr_payload(out_file: str, records_map: dict, details_map: dict) -> tuple[list, dict]:
    sorted_records = sorted(records_map.values(), key=lambda x: str(x.get("date", "")), reverse=True)
    valid_dkeys = {f"{r.get('unit_id', '')}__{r.get('job_number', '')}" for r in sorted_records}
    cleaned_details = {k: v for k, v in details_map.items() if k in valid_dkeys}
    for r in sorted_records:
        dk = f"{r.get('unit_id', '')}__{r.get('job_number', '')}"
        det = cleaned_details.get(dk)
        if det:
            if not r.get("award_amount") and det.get("amount"):
                amt = _parse_money_int(det.get("amount"))
                if amt:
                    r["award_amount"] = amt
            if not r.get("budget_amount") and det.get("budget"):
                bud = _parse_money_int(det.get("budget"))
                if bud:
                    r["budget_amount"] = bud
    # pcc_2yr.json 保留最新 12,000 筆（約近期 2～3 週或核心案）以維持首屏秒開，全量則由分季 shard 承載
    head_records = [encode_compact_award_tuple(r) for r in sorted_records[:12000]]
    payload = {
        "generated_at": datetime.datetime.now().isoformat(),
        "format": "tuple_v1",
        "total_2yr_count": len(sorted_records),
        "record_count": len(head_records),
        "detail_count": len(cleaned_details),
        "records": head_records,
        "details": cleaned_details,
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    return sorted_records, cleaned_details


def save_2yr_sharded(
    data_dir: str,
    out_file: str,
    records_map: dict,
    details_map: dict,
    fetched_2yr_dates: set[str],
) -> tuple[list, dict, list[dict]]:
    """將近 2 年全部決標案件依季度分片寫入 data/pcc_2yr_YYYYQ#.json，並更新 manifest 與 pcc_2yr.json。"""
    sorted_records, cleaned_details = save_2yr_payload(out_file, records_map, details_map)

    by_quarter: dict[str, list] = {}
    for r in sorted_records:
        q = date_to_quarter(r.get("date", ""))
        if q == "unknown":
            continue
        by_quarter.setdefault(q, []).append(encode_compact_award_tuple(r))

    shards_meta = []
    for q in sorted(by_quarter.keys(), reverse=True):
        tups = by_quarter[q]
        fname = f"pcc_2yr_{q}.json"
        fpath = os.path.join(data_dir, fname)
        shard_payload = {
            "generated_at": datetime.datetime.now().isoformat(),
            "format": "tuple_v1",
            "quarter": q,
            "record_count": len(tups),
            "records": tups,
        }
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(shard_payload, f, ensure_ascii=False, separators=(",", ":"))
        shards_meta.append({
            "quarter": q,
            "file": f"data/{fname}",
            "count": len(tups),
            "size_kb": round(os.path.getsize(fpath) / 1024, 1),
        })

    manifest_file = os.path.join(data_dir, "pcc_2yr_manifest.json")
    manifest_payload = {
        "generated_at": datetime.datetime.now().isoformat(),
        "total_records": len(sorted_records),
        "detail_count": len(cleaned_details),
        "fetched_dates": sorted(fetched_2yr_dates, reverse=True),
        "shards": shards_meta,
    }
    with open(manifest_file, "w", encoding="utf-8") as f:
        json.dump(manifest_payload, f, ensure_ascii=False, separators=(",", ":"))
    return sorted_records, cleaned_details, shards_meta


def compact_open_record(rec: dict) -> dict:
    """精簡等標期內公告欄位，保留 radar.html 所需資訊以大幅縮減 pcc_daily.json 體積。"""
    brief = rec.get("brief") or {}
    out = {
        "date": rec.get("date", ""),
        "unit_id": rec.get("unit_id", ""),
        "unit_name": rec.get("unit_name", ""),
        "dept_name": rec.get("dept_name", ""),
        "job_number": rec.get("job_number", ""),
        "budget_amount": rec.get("budget_amount"),
        "source_url": rec.get("source_url", ""),
        "brief": {
            "type": brief.get("type", ""),
            "title": brief.get("title", ""),
            "category": brief.get("category", ""),
        },
    }
    if rec.get("url"):
        out["url"] = rec["url"]
    return out


def is_open_tender_type(btype: str) -> bool:
    return (
        ("招標" in btype or "公開取得" in btype or "公開徵求" in btype or "公開閱覽" in btype)
        and "決標" not in btype
        and "無法決標" not in btype
        and "拒絕往來" not in btype
    )


def save_daily_payload(
    daily_file: str,
    daily_dates: list,
    daily_records: list,
    daily_details: dict,
    open_tenders: list | None = None,
    open_dates: list | None = None,
) -> None:
    if not daily_records and not open_tenders:
        return
    sorted_dates = sorted({str(d) for d in daily_dates if d}, reverse=True)
    sorted_open_dates = sorted({str(d) for d in (open_dates or []) if d}, reverse=True)
    sorted_recs = sorted(daily_records, key=lambda x: str(x.get("date", "")), reverse=True)
    sorted_open = sorted(open_tenders or [], key=lambda x: str(x.get("date", "")), reverse=True)
    daily_payload = {
        "generated_at": datetime.datetime.now().isoformat(),
        "latest_date": sorted_dates[0] if sorted_dates else (sorted_open_dates[0] if sorted_open_dates else ""),
        "dates": sorted_dates,
        "open_dates": sorted_open_dates,
        "record_count": len(sorted_recs),
        "open_tender_count": len(sorted_open),
        "records": sorted_recs,
        "open_tenders": sorted_open,
        "details": daily_details,
    }
    with open(daily_file, "w", encoding="utf-8") as f:
        json.dump(daily_payload, f, ensure_ascii=False, separators=(",", ":"))


def save_open_cache(cache_file: str, fetched_dates: set[str], open_map: dict, closed_map: dict) -> None:
    payload = {
        "updated_at": datetime.datetime.now().isoformat(),
        "fetched_dates": sorted(fetched_dates, reverse=True),
        "open_tenders": open_map,
        "closed_dates": closed_map,
    }
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))


def extract_radar_detail(target_rec: dict) -> dict:
    parsed = parse_detail_fields(target_rec["detail"])
    raw_d = target_rec["detail"]
    for rk, rv in raw_d.items():
        rv_s = str(rv or "").strip()
        if not rv_s:
            continue
        if not parsed.get("deadline") and "截止投標" in rk:
            parsed["deadline"] = rv_s
        if not parsed.get("method") and "招標方式" in rk:
            parsed["method"] = rv_s
        if not parsed.get("awardRule") and "決標方式" in rk:
            parsed["awardRule"] = rv_s
        if not parsed.get("deposit") and "押標金" in rk:
            parsed["deposit"] = rv_s
        if not parsed.get("period") and "履約期限" in rk:
            parsed["period"] = rv_s
        if not parsed.get("qual") and "廠商資格摘要" in rk:
            parsed["qual"] = rv_s
        if not parsed.get("location") and "履約地點" in rk:
            parsed["location"] = rv_s
    if target_rec.get("url") and not parsed.get("pccUrl"):
        parsed["pccUrl"] = target_rec["url"]
    return parsed


def sync_data_to_gdrive(file_paths: list[str]) -> None:
    """若本機已安裝並登入 gdrive CLI，自動將 pcc_daily.json 與 pcc_2yr.json 同步至 Google Drive data/ 資料夾。"""
    import shutil
    gdrive_bin = shutil.which("gdrive")
    if not gdrive_bin:
        print("[Google Drive] 未偵測到 gdrive CLI，略過雲端硬碟上傳。")
        return
    try:
        ls_res = subprocess.run(
            [gdrive_bin, "readonly", "ls", GDRIVE_DATA_FOLDER_ID, "--max", "50"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore"
        )
        existing = {}
        for line in ls_res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].endswith(".json"):
                existing[parts[1]] = parts[0]

        for fp in file_paths:
            if not fp or not os.path.exists(fp):
                continue
            fname = os.path.basename(fp)
            if fname in existing:
                subprocess.run([gdrive_bin, "mutate", "update", existing[fname], fp], check=True)
                print(f"[Google Drive] 已原位更新 {fname} (ID: {existing[fname]})")
            else:
                subprocess.run([gdrive_bin, "mutate", "upload", fp, "--parent", GDRIVE_DATA_FOLDER_ID], check=True)
                print(f"[Google Drive] 已上傳新檔 {fname} 至 data/ 資料夾")
    except Exception as e:
        print(f"[Google Drive] 同步失敗（不影響 GitHub 推送）：{e}")


def main():
    parser = argparse.ArgumentParser(description="同步採購網近 2 年決標大數據至 Google Drive 與 GitHub Pages")
    parser.add_argument("--repo", default=DEFAULT_REPO_DIR, help="網站本機資料夾路徑")
    parser.add_argument("--keywords", nargs="+", default=DEFAULT_KEYWORDS, help="要追蹤的標案關鍵字")
    parser.add_argument("--pages", type=int, default=2, help="每個關鍵字最多抓取頁數（預設 2 頁）")
    parser.add_argument("--max-details", type=int, default=40, help="本次最多補抓幾筆近2年標案的預算與決標金額")
    parser.add_argument("--max-daily-details", type=int, default=40, help="本次最多補抓幾筆每日公告詳情（Tab 1 決標與 Tab 2 招標平分）")
    parser.add_argument("--token", default="", help="選填 OpenFun API Token（亦可設 OPENFUN_API_TOKEN 或 .openfun_token）")
    parser.add_argument("--force-daily", action="store_true", help="忽略已快取日期，強制重抓近 3 個工作日清單")
    parser.add_argument("--open-period-days", type=int, default=35, help="同步等標期內（未截標）公告之回溯天數（預設 35 日）")
    parser.add_argument("--no-push", action="store_true", help="只存檔到資料夾，不執行 git push")
    parser.add_argument("--daily-only", action="store_true", help="只抓每日全量與近 35 日等標期內公告 pcc_daily.json（略過關鍵字補抓 pcc_2yr.json）")
    parser.add_argument("--skip-2yr", action="store_true", help="略過改寫 pcc_2yr.json")
    parser.add_argument("--backfill-2yr-days", type=int, default=7, help="近 2 年全量決標回補天數（首次全量設 730，日常排程預設 7）")
    parser.add_argument("--sync-gdrive", action="store_true", help="同步將 data/pcc_daily.json 與 pcc_2yr.json 上傳／原位更新至 Google Drive")
    args = parser.parse_args()

    token = load_api_token(args.repo, args.token)
    if token:
        print("[授權] 已載入 OpenFun API Token。")

    data_dir = os.path.join(args.repo, "data")
    os.makedirs(data_dir, exist_ok=True)
    out_file = os.path.join(data_dir, "pcc_2yr.json")
    manifest_file = os.path.join(data_dir, "pcc_2yr_manifest.json")

    cutoff_ymd = (datetime.date.today() - datetime.timedelta(days=730)).strftime("%Y%m%d")
    records_map = {}
    details_map = {}
    fetched_2yr_dates: set[str] = set()

    if os.path.exists(manifest_file):
        try:
            with open(manifest_file, "r", encoding="utf-8") as f:
                mf = json.load(f)
            fetched_2yr_dates = {str(d) for d in (mf.get("fetched_dates") or []) if str(d) >= cutoff_ymd}
            for sh in mf.get("shards") or []:
                sp = os.path.join(args.repo, sh.get("file", ""))
                if not os.path.exists(sp):
                    continue
                with open(sp, "r", encoding="utf-8") as sf:
                    sd = json.load(sf)
                for item in sd.get("records") or []:
                    r = decode_compact_award_tuple(item) if isinstance(item, list) else item
                    d = str(r.get("date", ""))
                    if d >= cutoff_ymd and r.get("brief"):
                        k = f"{d}_{r.get('unit_id', '')}__{r.get('job_number', '')}"
                        records_map[k] = r
        except Exception as e:
            print(f"[警告] 讀取近2年分片清單失敗：{e}")

    if os.path.exists(out_file):
        try:
            with open(out_file, "r", encoding="utf-8") as f:
                old = json.load(f)
            for item in old.get("records", []):
                r = decode_compact_award_tuple(item) if isinstance(item, list) else item
                d = str(r.get("date", ""))
                k = f"{d}_{r.get('unit_id', '')}__{r.get('job_number', '')}"
                if d >= cutoff_ymd and r.get("brief") and k not in records_map:
                    records_map[k] = r
            details_map = old.get("details", {}) or {}
            print(f"[載入舊庫] 現有 {len(records_map)} 筆近2年決標標案、{len(details_map)} 筆預算詳情（已快取 {len(fetched_2yr_dates)} 日）")
        except Exception as e:
            print(f"[警告] 讀取舊庫失敗，將重新建立：{e}")

    # 1. 抓取最新 3 個工作日的全量公告 + 近 N 日（預設 35 日）全量等標期內公告（供 Tab 1 & Tab 2）
    daily_file = os.path.join(data_dir, "pcc_daily.json")
    open_cache_file = os.path.join(data_dir, "pcc_open_dates_cache.json")
    daily_rec_map = {}
    cached_dates = set()
    daily_details = {}
    prev_open_map = {}
    open_fetched_dates = set()
    closed_dates_map = {}

    if os.path.exists(open_cache_file):
        try:
            with open(open_cache_file, "r", encoding="utf-8") as f:
                oc = json.load(f)
            open_fetched_dates = {str(d) for d in (oc.get("fetched_dates") or []) if d}
            for dk, ot in (oc.get("open_tenders") or {}).items():
                if isinstance(ot, dict) and ot.get("brief"):
                    prev_open_map[dk] = ot
            closed_dates_map = {str(k): str(v) for k, v in (oc.get("closed_dates") or {}).items()}
            print(f"[載入等標期快取] 已快取 {len(open_fetched_dates)} 日，暫存 {len(prev_open_map)} 筆等標期內候選")
        except Exception as e:
            print(f"[警告] 讀取等標期快取失敗，將重新建立：{e}")

    if os.path.exists(daily_file):
        try:
            with open(daily_file, "r", encoding="utf-8") as f:
                old_daily = json.load(f)
            for r in old_daily.get("records", []):
                d = str(r.get("date", ""))
                uk = f"{d}_{r.get('unit_id', '')}__{r.get('job_number', '')}"
                if d and r.get("brief"):
                    daily_rec_map[uk] = r
                    cached_dates.add(d)
            for cd in old_daily.get("dates", []):
                if cd:
                    cached_dates.add(str(cd))
            for ot in old_daily.get("open_tenders", []) or []:
                dk = f"{ot.get('unit_id', '')}__{ot.get('job_number', '')}"
                if ot.get("brief") and dk not in prev_open_map:
                    prev_open_map[dk] = compact_open_record(ot)
            daily_details = old_daily.get("details", {}) or {}
            if daily_rec_map:
                print(f"[載入每日快取] 現有 {len(cached_dates)} 日共 {len(daily_rec_map)} 筆公告、{len(daily_details)} 筆詳情、{len(prev_open_map)} 筆等標期內")
        except Exception as e:
            print(f"[警告] 讀取每日快取失敗，將重新建立：{e}")

    today_ymd = datetime.date.today().strftime("%Y%m%d")
    yesterday_ymd = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%Y%m%d")
    refresh_dates = {today_ymd, yesterday_ymd}

    open_days = max(7, args.open_period_days)
    spdt_cutoff = (datetime.date.today() - datetime.timedelta(days=open_days)).strftime("%Y%m%d")
    open_map = {
        dk: ot for dk, ot in prev_open_map.items()
        if str(ot.get("date", "")) >= spdt_cutoff and not is_deadline_expired((daily_details.get(dk) or {}).get("deadline", ""))
    }
    closed_dates_map = {dk: d for dk, d in closed_dates_map.items() if d >= spdt_cutoff}
    open_fetched_dates = {d for d in open_fetched_dates if d >= spdt_cutoff}

    list_429_aborted = False
    fetched_new_days = 0
    print(f"[全量等標期同步] 掃描近 {open_days} 日每日全量公告（{spdt_cutoff} ~ {today_ymd}）...")
    for offset in range(0, open_days + 1):
        d_str = (datetime.date.today() - datetime.timedelta(days=offset)).strftime("%Y%m%d")
        if (d_str in open_fetched_dates) and (d_str not in refresh_dates) and not args.force_daily:
            continue
        try:
            d_data = fetch_json(f"{API_BASE}/listbydate?date={d_str}", timeout=20, token=token)
            recs = d_data.get("records", [])
            open_fetched_dates.add(d_str)
            fetched_new_days += 1
            if offset <= 10 and recs:
                for rec in recs:
                    uk = f"{rec.get('date', d_str)}_{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
                    daily_rec_map[uk] = rec
            open_cnt_day = 0
            for rec in recs:
                btype = str((rec.get("brief") or {}).get("type", ""))
                dk = f"{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
                rec_date = str(rec.get("date", d_str))
                if not dk or dk == "__":
                    continue
                if "決標" in btype or "無法決標" in btype or "拒絕往來" in btype:
                    if dk not in closed_dates_map or closed_dates_map[dk] < rec_date:
                        closed_dates_map[dk] = rec_date
                elif is_open_tender_type(btype):
                    if dk not in open_map or str(open_map[dk].get("date", "")) <= rec_date:
                        open_map[dk] = compact_open_record(rec)
                    open_cnt_day += 1
            print(f"  取得 {d_str}：全量 {len(recs)} 筆（招標中 {open_cnt_day} 筆）", flush=True)
            if fetched_new_days % 5 == 0:
                save_open_cache(open_cache_file, open_fetched_dates, open_map, closed_dates_map)
        except RateLimitError as e:
            print(f"  [429 保護] 無法取得 {d_str}（{e}），保存目前等標期快取並繼續後續步驟。")
            list_429_aborted = True
            save_open_cache(open_cache_file, open_fetched_dates, open_map, closed_dates_map)
            break
        except Exception as e:
            print(f"  跳過 {d_str}：{e}")
        time.sleep(0.8)

    save_open_cache(open_cache_file, open_fetched_dates, open_map, closed_dates_map)

    non_empty_dates = sorted({str(r.get("date", "")) for r in daily_rec_map.values() if r.get("date")}, reverse=True)
    daily_dates = non_empty_dates[:3]
    if daily_dates:
        keep_dates = set(daily_dates)
        daily_records = [r for r in daily_rec_map.values() if str(r.get("date", "")) in keep_dates]
    else:
        daily_records = []

    # 2. Tab 1 決標案 + Tab 2 招標中重點案：平分 max_daily_details 補抓詳情
    award_candidates = []
    radar_candidates = []
    for rec in daily_records:
        brief = rec.get("brief") or {}
        btype = str(brief.get("type", ""))
        cat = str(brief.get("category", ""))
        title = str(brief.get("title", ""))
        is_rel = ("工程" in cat) or ("勞務" in cat) or any(k in title for k in RADAR_PRIORITY_KEYWORDS)
        if not is_rel:
            continue
        if "決標" in btype and "無法決標" not in btype:
            award_candidates.append(rec)
        elif is_open_tender_type(btype):
            radar_candidates.append(rec)

    def _kw_date_key(rec: dict, priority_kws: tuple) -> tuple:
        brief = rec.get("brief") or {}
        title = str(brief.get("title", ""))
        cat = str(brief.get("category", ""))
        has_kw = any(k in title for k in priority_kws)
        return (0 if has_kw else 1, 0 if ("勞務" in cat or "工程" in cat) else 1, -int(str(rec.get("date", "0")) or 0))

    award_candidates.sort(key=lambda r: _kw_date_key(r, CORE_BIGDATA_KEYWORDS))
    radar_candidates.sort(key=lambda r: _kw_date_key(r, RADAR_PRIORITY_KEYWORDS))

    half_quota = max(1, args.max_daily_details // 2) if args.max_daily_details > 0 else 0
    rem_quota = max(0, args.max_daily_details - half_quota)

    def fetch_daily_details_batch(cands: list[dict], limit: int, label: str) -> int:
        cnt = 0
        consec_429 = 0
        for rec in cands:
            if cnt >= limit:
                break
            uid = str(rec.get("unit_id", ""))
            job = str(rec.get("job_number", ""))
            dkey = f"{uid}__{job}"
            if not uid or not job or dkey in daily_details:
                continue
            btype = str((rec.get("brief") or {}).get("type", ""))
            if dkey in details_map and "決標" in btype:
                daily_details[dkey] = details_map[dkey]
                continue
            try:
                tdata = fetch_json(f"{API_BASE}/tender?unit_id={urllib.parse.quote(uid)}&job_number={urllib.parse.quote(job)}", timeout=12, token=token)
                consec_429 = 0
                trecs = tdata.get("records", [])
                if "決標" in btype:
                    target_rec = next((r for r in trecs if "決標" in str((r.get("brief") or {}).get("type", "")) and r.get("detail")), None)
                else:
                    target_rec = next((r for r in reversed(trecs) if r.get("detail")), None)
                if not target_rec:
                    target_rec = next((r for r in reversed(trecs) if r.get("detail")), None)
                if target_rec and target_rec.get("detail"):
                    det = extract_radar_detail(target_rec)
                    daily_details[dkey] = det
                    if "決標" in btype and dkey in records_map_by_dkey():
                        details_map[dkey] = det
                    cnt += 1
                    if cnt % 10 == 0:
                        save_daily_payload(daily_file, daily_dates, daily_records, daily_details, open_dates=sorted(open_fetched_dates))
                        print(f"  [{label}] 已補抓詳情：{cnt}/{limit}")
            except RateLimitError as e:
                print(f"  [429 保護] {label} 詳情抓取達重試上限：{e}")
                consec_429 += 1
                if consec_429 >= 2:
                    break
            except Exception:
                pass
            time.sleep(0.8)
        return cnt

    def records_map_by_dkey():
        return {f"{r.get('unit_id', '')}__{r.get('job_number', '')}" for r in records_map.values()}

    if args.max_daily_details > 0:
        got_a = fetch_daily_details_batch(award_candidates, half_quota, "Tab 1 決標開發")
        got_r = fetch_daily_details_batch(radar_candidates, rem_quota, "Tab 2 招標雷達")
        print(f"[每日詳情] 本次新增 Tab 1 決標詳情 {got_a} 筆、Tab 2 招標詳情 {got_r} 筆")

    if daily_records or open_map:
        open_tenders = []
        for dk, rec in open_map.items():
            rec_date = str(rec.get("date", ""))
            if rec_date < spdt_cutoff:
                continue
            if dk in closed_dates_map and closed_dates_map[dk] >= rec_date:
                continue
            if is_deadline_expired((daily_details.get(dk) or {}).get("deadline", "")):
                continue
            open_tenders.append(rec)

        valid_daily_keys = {f"{r.get('unit_id', '')}__{r.get('job_number', '')}" for r in daily_records} | {
            f"{r.get('unit_id', '')}__{r.get('job_number', '')}" for r in open_tenders
        }
        daily_details = {k: v for k, v in daily_details.items() if k in valid_daily_keys}
        save_daily_payload(
            daily_file,
            daily_dates,
            daily_records,
            daily_details,
            open_tenders=open_tenders,
            open_dates=sorted(open_fetched_dates),
        )
        print(f"[每日存檔] {daily_file}（近3日 {len(daily_records)} 筆｜等標期內全量 {len(open_tenders)} 筆｜含 {len(daily_details)} 筆詳情）")
    else:
        print("[每日存檔] 本次未取得有效每日公告資料（請檢查限流或稍後重試）。")

    # 3. 更新 Tab 3（近 2 年全量決標大數據分析：分季分片儲存 data/pcc_2yr_YYYYQ#.json + manifest）
    skip_2yr = args.skip_2yr or (args.daily_only and os.path.exists(out_file))
    if not skip_2yr:
        new_cnt = 0
        # 3A. 將最新 3 日全量決標公告與 open_fetched_dates 已抓到的歷史日併入
        for rec in daily_records:
            d = str(rec.get("date", ""))
            if d < cutoff_ymd:
                continue
            brief = rec.get("brief") or {}
            btype = str(brief.get("type", ""))
            if "決標" not in btype or "無法決標" in btype:
                continue
            uk = f"{d}_{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
            if uk not in records_map:
                records_map[uk] = rec
                new_cnt += 1
            dk = f"{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
            if dk in daily_details and dk not in details_map:
                details_map[dk] = daily_details[dk]

        # 3B. 近 N 日全量決標公告回補（--backfill-2yr-days，首次設 730 抓齊兩年全台全量決標！）
        backfill_days = max(0, min(730, args.backfill_2yr_days))
        rate_limited_abort = False
        if backfill_days > 0:
            print(f"[近2年全量回補] 掃描近 {backfill_days} 日每日全量決標公告（已快取日將自動跳過）...", flush=True)
            bf_fetched = 0
            for offset in range(0, backfill_days + 1):
                d_str = (datetime.date.today() - datetime.timedelta(days=offset)).strftime("%Y%m%d")
                if d_str < cutoff_ymd:
                    break
                if (d_str in fetched_2yr_dates) and (d_str not in refresh_dates) and not args.force_daily:
                    continue
                try:
                    d_data = fetch_json(f"{API_BASE}/listbydate?date={d_str}", timeout=20, token=token)
                    recs = d_data.get("records", [])
                    fetched_2yr_dates.add(d_str)
                    bf_fetched += 1
                    day_awards = 0
                    for rec in recs:
                        btype = str((rec.get("brief") or {}).get("type", ""))
                        if "決標" not in btype or "無法決標" in btype:
                            continue
                        d = str(rec.get("date", d_str))
                        uk = f"{d}_{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
                        if uk not in records_map:
                            records_map[uk] = rec
                            new_cnt += 1
                        day_awards += 1
                    if recs or bf_fetched % 10 == 0:
                        print(f"  [2年回補] {d_str}：全量 {len(recs)} 筆（決標 {day_awards} 筆｜累計 {len(records_map)} 筆）", flush=True)
                    if bf_fetched % 20 == 0:
                        save_2yr_sharded(data_dir, out_file, records_map, details_map, fetched_2yr_dates)
                        print(f"  [2年斷點存檔] 已完成 {bf_fetched} 日，累計 {len(records_map)} 筆決標案", flush=True)
                except RateLimitError as e:
                    print(f"  [429 斷點] 回補 {d_str} 遭遇限流（{e}），立即存檔斷點並進入下一步。", flush=True)
                    rate_limited_abort = True
                    save_2yr_sharded(data_dir, out_file, records_map, details_map, fetched_2yr_dates)
                    break
                except Exception as e:
                    print(f"  跳過 {d_str}：{e}", flush=True)
                time.sleep(0.35)

        # 3C. 若關鍵字有額外設定（--pages > 0 且未遇 429），補抓重點關鍵字
        consecutive_429 = 0
        for kw in (args.keywords if args.pages > 0 and not rate_limited_abort else []):
            if rate_limited_abort:
                break
            print(f"[近2年大數據｜關鍵字] {kw} ...")
            for page in range(1, args.pages + 1):
                url = f"{API_BASE}/searchbytitle?query={urllib.parse.quote(kw)}&page={page}"
                try:
                    data = fetch_json(url, timeout=15, token=token)
                    consecutive_429 = 0
                except RateLimitError as e:
                    print(f"  第 {page} 頁觸發限流：{e}")
                    consecutive_429 += 1
                    if consecutive_429 >= 2:
                        print("[斷點保護] 連續 2 次觸發 429 限流，保存目前進度並跳至詳情補抓。")
                        rate_limited_abort = True
                    break
                except Exception as e:
                    print(f"  第 {page} 頁失敗：{e}")
                    break
                recs = data.get("records", [])
                if not recs:
                    break
                all_older = True
                for rec in recs:
                    d = str(rec.get("date", ""))
                    if d >= cutoff_ymd:
                        all_older = False
                    if d < cutoff_ymd:
                        continue
                    btype = str((rec.get("brief") or {}).get("type", ""))
                    if "決標" not in btype or "無法決標" in btype:
                        continue
                    uk = f"{d}_{rec.get('unit_id', '')}__{rec.get('job_number', '')}"
                    if uk not in records_map:
                        records_map[uk] = rec
                        new_cnt += 1
                if all_older:
                    break
                time.sleep(0.5)

        # 3D. 增量補抓核心重點標案詳情（底價與預算）
        sorted_records = sorted(records_map.values(), key=lambda x: str(x.get("date", "")), reverse=True)
        fetched_details = 0
        consecutive_429 = 0
        for rec in sorted_records:
            if fetched_details >= args.max_details or rate_limited_abort:
                break
            title = str((rec.get("brief") or {}).get("title", ""))
            if not any(kw in title for kw in CORE_BIGDATA_KEYWORDS):
                continue
            uid = str(rec.get("unit_id", ""))
            job = str(rec.get("job_number", ""))
            dkey = f"{uid}__{job}"
            if not uid or not job or dkey in details_map:
                continue
            if dkey in daily_details:
                details_map[dkey] = daily_details[dkey]
                continue
            turl = f"{API_BASE}/tender?unit_id={urllib.parse.quote(uid)}&job_number={urllib.parse.quote(job)}"
            try:
                tdata = fetch_json(turl, timeout=12, token=token)
                consecutive_429 = 0
                trecs = tdata.get("records", [])
                award_rec = next((r for r in trecs if "決標" in str((r.get("brief") or {}).get("type", ""))), None)
                if not award_rec and trecs:
                    award_rec = trecs[-1]
                if award_rec and award_rec.get("detail"):
                    parsed = parse_detail_fields(award_rec["detail"])
                    if award_rec.get("url") and not parsed.get("pccUrl"):
                        parsed["pccUrl"] = award_rec["url"]
                    details_map[dkey] = parsed
                    fetched_details += 1
                    if fetched_details % 15 == 0:
                        save_2yr_sharded(data_dir, out_file, records_map, details_map, fetched_2yr_dates)
                        print(f"  [近2年斷點存檔] 已補抓預算詳情：{fetched_details}/{args.max_details}")
            except RateLimitError as e:
                print(f"  [429 中斷] 近2年詳情查詢達重試上限：{e}")
                consecutive_429 += 1
                if consecutive_429 >= 2:
                    break
            except Exception:
                pass
            time.sleep(0.8)

        sorted_records, details_map, shards_meta = save_2yr_sharded(
            data_dir, out_file, records_map, details_map, fetched_2yr_dates
        )
        print(f"[近2年分季存檔] 總計 {len(sorted_records)} 筆（新增 {new_cnt} 筆｜{len(shards_meta)} 個季度分片｜含 {len(details_map)} 筆預算詳情）")
    else:
        print(f"[略過近2年] 已略過改寫 {out_file}。")

    if args.sync_gdrive:
        sync_files = [daily_file, out_file, manifest_file] + [
            os.path.join(data_dir, f) for f in sorted(os.listdir(data_dir)) if f.startswith("pcc_2yr_") and f.endswith(".json")
        ]
        sync_data_to_gdrive(list(dict.fromkeys(sync_files)))

    if not args.no_push and os.path.isdir(os.path.join(args.repo, ".git")):
        try:
            candidate_files = ["sync_pcc_bigdata.py", "data/pcc_2yr.json", "data/pcc_2yr_manifest.json", "data/pcc_daily.json"] + [
                f"data/{f}" for f in sorted(os.listdir(data_dir)) if f.startswith("pcc_2yr_") and f.endswith(".json")
            ]
            files_to_add = [fp for fp in dict.fromkeys(candidate_files) if os.path.exists(os.path.join(args.repo, fp))]
            if not files_to_add:
                print("[GitHub Pages] 無可提交之目標檔案。")
                return
            subprocess.run(["git", "-C", args.repo, "add", *files_to_add], check=True)
            diff_res = subprocess.run(["git", "-C", args.repo, "diff", "--cached", "--quiet"])
            if diff_res.returncode == 0:
                print("[GitHub Pages] 資料庫與同步腳本無異動，無須重新推送。")
            else:
                msg = f"Sync PCC bigdata ({datetime.date.today().isoformat()})"
                subprocess.run(["git", "-C", args.repo, "commit", "-m", msg], check=True)
                subprocess.run(["git", "-C", args.repo, "push"], check=True)
                print("[GitHub Pages] 已自動推送更新，手機與電腦開啟 radar.html 即可秒讀！")
        except Exception as e:
            print(f"[警告] git push 失敗（但 Google Drive 本地檔案已儲存完成）：{e}")


if __name__ == "__main__":
    main()