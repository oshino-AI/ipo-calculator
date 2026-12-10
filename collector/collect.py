"""공모주 데이터를 모아 web/public/data/ipos.json 에 저장한다.

  python collector/collect.py            # 최근 3페이지 + 진행 중인 종목 갱신
  python collector/collect.py --pages 6  # 더 오래된 종목까지 채우기

수집에 실패하면 기존 파일을 그대로 두고 오류 코드로 끝난다. 앱은 마지막 정상 데이터를 계속 쓴다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sources  # noqa: E402

KST = timezone(timedelta(hours=9))
OUT = Path(__file__).parent.parent / "web" / "public" / "data" / "ipos.json"
MARKET_CLOSE = (15, 40)
SETTLED_DAYS = 3  # 상장 후 이 기간이 지나고 가격이 확정되면 더 이상 다시 읽지 않는다.


def is_settled(ipo: dict, today: str) -> bool:
    list_date = ipo.get("listDate")
    if not (ipo.get("priceFinal") and list_date):
        return False
    return (datetime.fromisoformat(today) - datetime.fromisoformat(list_date)).days > SETTLED_DAYS


GONE_RUNS = 2  # 철회로 보려면 연속으로 이만큼 사라진 상태여야 한다. 사이트의 일시적인 오류로 지우지 않기 위해서다.


def note_missing(ipo: dict, listed: set[int], warnings: list[str]) -> None:
    """38에서 상세 페이지가 지워진 종목을 철회로 표시할지 정한다.

    잘못 판단하면 앱이 사용자의 청약 기록까지 지우므로 아래를 모두 만족할 때만 철회로 본다.
    - 상세 페이지가 '해당 정보가 없습니다'로 지워졌다 (호출한 쪽에서 확인)
    - 청약 일정표와 신규상장 목록 어디에도 없다
    - 시초가가 없다 (한 번도 거래되지 않았다)
    - 위 상태가 GONE_RUNS번 연속으로 확인됐다
    """
    if ipo["no"] in listed or ipo.get("open"):
        ipo.pop("goneCount", None)
        return
    ipo["goneCount"] = ipo.get("goneCount", 0) + 1
    if ipo["goneCount"] >= GONE_RUNS and not ipo.get("withdrawn"):
        ipo["withdrawn"] = True
        warnings.append(f"{ipo.get('name', ipo['no'])}: 38에서 사라져 철회로 표시")


FOLLOWING_DATES = ("subEnd", "allocDate", "payDate", "refundDate", "listDate")


def apply_detail(old: dict, detail: dict) -> dict:
    """상세 페이지 값을 합친다. 청약 시작일이 바뀌었으면 그 뒤 일정은 새 값으로 바꾼다.

    일정이 미뤄지면 38은 상장일 등을 비워 두기도 하는데, merge는 빈 값이면 옛 값을 남긴다.
    옛 상장일이 남으면 아직 청약도 안 한 종목이 상장 예정이나 상장 완료에 뜨므로 비워진 값도 그대로 따른다.
    """
    merged = merge(old, detail)
    if old.get("subStart") and detail.get("subStart") and old["subStart"] != detail["subStart"]:
        for key in FOLLOWING_DATES:
            if detail.get(key):
                merged[key] = detail[key]
            else:
                merged.pop(key, None)
    return merged


def merge(old: dict, new: dict) -> dict:
    """새 값이 비어 있으면 이전 값을 지킨다. 사이트 구조가 잠깐 바뀌어도 데이터가 지워지지 않는다."""
    merged = dict(old)
    for key, value in new.items():
        if value not in (None, "", []):
            merged[key] = value
    return merged


def reconcile_prices(prices: dict, open38: int | None, close38: int | None) -> dict:
    """네이버 일봉은 상장 후 액면분할 등이 있으면 과거 가격까지 수정된다.

    시가와 종가가 같은 비율로 38과 다르면 수정주가로 보고 실제 상장일 가격으로 되돌린다.
    비율이 다르면 어느 쪽이 맞는지 알 수 없으므로 네이버 값을 두고 확인 표시를 남긴다.
    """
    result = {**prices, "priceCheck": False}
    if not open38 or open38 == prices["open"]:
        return result
    open_ratio = open38 / prices["open"]
    if close38 and prices["close"] and abs(close38 / prices["close"] / open_ratio - 1) < 0.02:
        result.update(open=open38, close=close38, high=round(prices["high"] * open_ratio),
                      low=round(prices["low"] * open_ratio))
    else:
        result["priceCheck"] = True
    return result


def update_prices(ipo: dict, now: datetime, warnings: list[str]) -> None:
    list_date, code = ipo.get("listDate"), ipo.get("code")
    today = now.date().isoformat()
    if not (list_date and code) or list_date > today or ipo.get("priceFinal"):
        return
    final = list_date < today or (now.hour, now.minute) >= MARKET_CLOSE
    try:
        prices = sources.fetch_prices(code, list_date)
    except Exception as e:  # 네이버가 막혀도 38 값으로 대신한다.
        warnings.append(f"{ipo['name']}: 네이버 시세 실패 ({e.__class__.__name__})")
        prices = None
    if prices:
        ipo.update(reconcile_prices(prices, ipo.get("open38"), ipo.get("close38")),
                   priceSource="naver", priceFinal=final)
        if ipo.get("priceCheck"):
            warnings.append(f"{ipo['name']}: 시초가 불일치 (네이버 {prices['open']}, 38 {ipo.get('open38')})")
    elif ipo.get("open38"):
        ipo.update(open=ipo["open38"], close=ipo.get("close38"), priceSource="38")


def collect(pages: int, now: datetime) -> dict:
    today = now.date().isoformat()
    previous: dict[int, dict] = {}
    if OUT.exists():
        previous = {i["no"]: i for i in json.loads(OUT.read_text(encoding="utf-8"))["ipos"]}

    schedule, listings = sources.fetch_lists(pages)
    if not schedule or not listings:
        raise RuntimeError(f"38 목록을 읽지 못했습니다 (일정 {len(schedule)}건, 상장 {len(listings)}건)")

    base = {no: dict(ipo) for no, ipo in previous.items()}
    for row in schedule + listings:
        base[row["no"]] = merge(base.get(row["no"], {}), row)

    listed = {row["no"] for row in schedule + listings}
    warnings: list[str] = []
    failed = attempted = 0
    for no, ipo in base.items():
        # 철회로 표시된 종목은 목록에 다시 올라오기 전까지 더 읽지 않는다.
        if ipo.get("withdrawn") and no not in listed:
            continue
        if not is_settled(ipo, today):
            attempted += 1
            try:
                detail = sources.fetch_detail(no)
                if not detail["underwriters"] and not detail["subStart"]:
                    raise ValueError("상세 항목이 비어 있음")
                base[no] = ipo = apply_detail(ipo, detail)
                # 다시 확인되면 철회 표시를 거둔다.
                ipo.pop("goneCount", None)
                ipo.pop("withdrawn", None)
            except sources.NotFound:
                note_missing(ipo, listed, warnings)
                continue
            except Exception as e:
                failed += 1
                warnings.append(f"{ipo.get('name', no)}: 상세 읽기 실패 ({e.__class__.__name__})")
        update_prices(ipo, now, warnings)

    if attempted and failed > attempted / 2:
        raise RuntimeError(f"상세 페이지 {attempted}건 중 {failed}건 실패: 사이트 구조 변경 가능성")

    ipos = sorted(base.values(), key=lambda i: i.get("subStart") or i.get("listDate") or "", reverse=True)
    return {"updatedAt": now.isoformat(timespec="minutes"), "warnings": warnings, "ipos": ipos}


def write_atomic(data: dict) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, OUT)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=3)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        data = collect(args.pages, datetime.now(KST))
    except Exception as e:
        print(f"수집 실패, 기존 파일 유지: {e}", file=sys.stderr)
        return 1
    write_atomic(data)
    print(f"{len(data['ipos'])}개 종목 저장, 경고 {len(data['warnings'])}건")
    for w in data["warnings"]:
        print(" -", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
