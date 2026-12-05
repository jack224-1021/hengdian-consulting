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
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

API_BASE = "https://pcc-api.openfun.app/api"
DEFAULT_REPO_DIR = r"G:\我的雲端硬碟\antigravity\hengdian-website"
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
    "User-Agent": "Hengdian-PCC-Sync/1.0 (+https://jack224-1021.github.io/hengdian-consulting/)"
}


def fetch_json(url: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            if "429" in str(e):
                raise e
            if attempt == 0:
                time.sleep(2.0)
            else:
                raise e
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


def main():
    parser = argparse.ArgumentParser(description="同步採購網近 2 年決標大數據至 Google Drive 與 GitHub Pages")
    parser.add_argument("--repo", default=DEFAULT_REPO_DIR, help="網站本機資料夾路徑")
    parser.add_argument("--keywords", nargs="+", default=DEFAULT_KEYWORDS, help="要追蹤的標案關鍵字")
    parser.add_argument("--pages", type=int, default=8, help="每個關鍵字最多抓取頁數")
    parser.add_argument("--max-details", type=int, default=150, help="本次最多補抓幾筆標案的預算與決標金額")
    parser.add_argument("--no-push", action="store_true", help="只存檔到 Google Drive 資料夾，不執行 git push")
    parser.add_argument("--daily-only", action="store_true", help="只抓最新 3 日全量公告 pcc_daily.json（最省請求、不易觸發 429）")
    args = parser.parse_args()

    data_dir = os.path.join(args.repo, "data")
    os.makedirs(data_dir, exist_ok=True)
    out_file = os.path.join(data_dir, "pcc_2yr.json")

    cutoff_ymd = (datetime.date.today() - datetime.timedelta(days=730)).strftime("%Y%m%d")
    records_map = {}
    details_map = {}

    if os.path.exists(out_file):
        try:
            with open(out_file, "r", encoding="utf-8") as f:
                old = json.load(f)
            for r in old.get("records", []):
                d = str(r.get("date", ""))
                k = f"{d}_{r.get('unit_id', '')}__{r.get('job_number', '')}"
                if d >= cutoff_ymd and r.get("brief"):
                    records_map[k] = r
            details_map = old.get("details", {}) or {}
            print(f"[載入舊庫] 現有 {len(records_map)} 筆標案、{len(details_map)} 筆預算詳情")
        except Exception as e:
            print(f"[警告] 讀取舊庫失敗，將重新建立：{e}")

    # 1. 依關鍵字抓取近 2 年決標案
    new_cnt = 0
    if args.daily_only:
        args.keywords = []
        args.max_details = 0
    for kw in args.keywords:
        print(f"[搜尋關鍵字] {kw} ...")
        for page in range(1, args.pages + 1):
            url = f"{API_BASE}/searchbytitle?query={urllib.parse.quote(kw)}&page={page}"
            try:
                data = fetch_json(url, timeout=15)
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
            time.sleep(0.4)

    # 2. 補抓尚未讀取預算與決標金額的標案詳情
    sorted_records = sorted(records_map.values(), key=lambda x: str(x.get("date", "")), reverse=True)
    fetched_details = 0
    for rec in sorted_records:
        if fetched_details >= args.max_details:
            break
        uid = str(rec.get("unit_id", ""))
        job = str(rec.get("job_number", ""))
        dkey = f"{uid}__{job}"
        if not uid or not job or dkey in details_map:
            continue
        turl = f"{API_BASE}/tender?unit_id={urllib.parse.quote(uid)}&job_number={urllib.parse.quote(job)}"
        try:
            tdata = fetch_json(turl, timeout=12)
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
                if fetched_details % 10 == 0:
                    print(f"  已補抓預算詳情：{fetched_details}/{args.max_details}")
        except Exception:
            pass
        time.sleep(0.75)

    # 清理超過 2 年的詳情鍵值
    valid_dkeys = {f"{r.get('unit_id', '')}__{r.get('job_number', '')}" for r in sorted_records}
    details_map = {k: v for k, v in details_map.items() if k in valid_dkeys}

    payload = {
        "generated_at": datetime.datetime.now().isoformat(),
        "record_count": len(sorted_records),
        "detail_count": len(details_map),
        "records": sorted_records,
        "details": details_map,
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[存檔完成] {out_file}（新增 {new_cnt} 筆標案｜總計 {len(sorted_records)} 筆｜含 {len(details_map)} 筆預算詳情）")

    # 3. 抓取最新 3 個工作日的全量公告存進 data/pcc_daily.json（供手機與線上版決標開發＆招標雷達秒開）
    daily_file = os.path.join(data_dir, "pcc_daily.json")
    daily_records = []
    daily_dates = []
    daily_details = {}
    print("[每日全量] 正在抓取最新 3 個工作日公告...")
    for offset in range(0, 10):
        if len(daily_dates) >= 3:
            break
        d_str = (datetime.date.today() - datetime.timedelta(days=offset)).strftime("%Y%m%d")
        try:
            d_data = fetch_json(f"{API_BASE}/listbydate?date={d_str}", timeout=20)
            recs = d_data.get("records", [])
            if recs:
                daily_dates.append(d_str)
                daily_records.extend(recs)
                print(f"  取得 {d_str}：{len(recs)} 筆")
        except Exception as e:
            print(f"  跳過 {d_str}：{e}")
        time.sleep(0.5)

    # 順便幫最新一天的工程／勞務重點標案補抓預算與聯絡電話（最多 30 筆）
    daily_detail_fetched = 0
    for rec in daily_records:
        if daily_detail_fetched >= 30:
            break
        brief = rec.get("brief") or {}
        cat = str(brief.get("category", ""))
        title = str(brief.get("title", ""))
        if not ("工程" in cat or "勞務" in cat or any(k in title for k in ["工程", "出流管制", "水土保持", "設計監造", "排水"])):
            continue
        uid = str(rec.get("unit_id", ""))
        job = str(rec.get("job_number", ""))
        dkey = f"{uid}__{job}"
        if not uid or not job or dkey in daily_details:
            continue
        if dkey in details_map:
            daily_details[dkey] = details_map[dkey]
            continue
        try:
            tdata = fetch_json(f"{API_BASE}/tender?unit_id={urllib.parse.quote(uid)}&job_number={urllib.parse.quote(job)}", timeout=12)
            trecs = tdata.get("records", [])
            target_rec = next((r for r in reversed(trecs) if r.get("detail")), None)
            if target_rec and target_rec.get("detail"):
                parsed = parse_detail_fields(target_rec["detail"])
                # Also extract radar fields (deadline, method, awardRule, deposit, period, qual)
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
                if target_rec.get("url") and not parsed.get("pccUrl"):
                    parsed["pccUrl"] = target_rec["url"]
                daily_details[dkey] = parsed
                daily_detail_fetched += 1
        except Exception:
            pass
        time.sleep(0.6)

    if daily_records:
        daily_payload = {
            "generated_at": datetime.datetime.now().isoformat(),
            "latest_date": daily_dates[0] if daily_dates else "",
            "dates": daily_dates,
            "record_count": len(daily_records),
            "records": daily_records,
            "details": daily_details,
        }
        with open(daily_file, "w", encoding="utf-8") as f:
            json.dump(daily_payload, f, ensure_ascii=False, separators=(",", ":"))
        print(f"[每日存檔] {daily_file}（{len(daily_dates)} 日共 {len(daily_records)} 筆｜含 {len(daily_details)} 筆詳情）")

    if not args.no_push and os.path.isdir(os.path.join(args.repo, ".git")):
        try:
            subprocess.run(["git", "-C", args.repo, "add", "data/pcc_2yr.json", "data/pcc_daily.json"], check=True)
            msg = f"Sync PCC 2yr bigdata ({datetime.date.today().isoformat()})"
            res = subprocess.run(["git", "-C", args.repo, "commit", "-m", msg], capture_output=True, text=True)
            if res.returncode == 0:
                subprocess.run(["git", "-C", args.repo, "push"], check=True)
                print("[GitHub Pages] 已自動推送更新，手機與電腦開啟 radar.html 即可秒讀！")
            else:
                print("[GitHub Pages] 資料庫無異動，無須重新推送。")
        except Exception as e:
            print(f"[警告] git push 失敗（但 Google Drive 本地檔案已儲存完成）：{e}")


if __name__ == "__main__":
    main()