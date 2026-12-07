"""이자리: 계약 전 자리 검증 MCP 서버.

환경변수
  KAKAO_REST_KEY   카카오 디벨로퍼스 REST API 키
  DATA_GO_KR_KEY   공공데이터포털 일반 인증키(Decoding)
  BASE_YM          (선택) 기준 연월 YYYYMM. 고정하면 심사 기간에 결과가 흔들리지 않음
  CONVERSION_RATE  (선택) 전월세 전환율, 기본 0.05

실행: python ijari.py            # stdio
      python ijari.py http       # streamable-http, 0.0.0.0:8000/mcp (빌더 배포용)
"""
import logging
import math
import os
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from typing import Annotated, Literal

import httpx
from pydantic import Field

from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x (requirements.txt에 고정)

logging.getLogger("httpx").setLevel(logging.WARNING)  # 요청 URL의 serviceKey가 서버 로그에 찍히지 않게

KAKAO = "https://dapi.kakao.com/v2/local"
MOLIT = "https://apis.data.go.kr/1613000"
SBIZ = "https://apis.data.go.kr/B553077/api/open/sdsc2"
RENT_API = {  # 국토부 전월세 실거래가
    "아파트": "RTMSDataSvcAptRent/getRTMSDataSvcAptRent",
    "오피스텔": "RTMSDataSvcOffiRent/getRTMSDataSvcOffiRent",
    "빌라": "RTMSDataSvcRHRent/getRTMSDataSvcRHRent",  # 연립·다세대
    "원룸": "RTMSDataSvcSHRent/getRTMSDataSvcSHRent",  # 단독·다가구
}
MONTHS = 6
PAGE = 1000  # 공공데이터 API 한 페이지 최대 건수
MIN_COMPS = 5
BAND = 0.10  # 중앙값 대비 ±10% 안이면 적정
PYEONG = 3.3058
DISCLAIMER = "공공 실거래 데이터 기반 참고 정보이며 법률·투자 자문이 아닙니다."

mcp = Server("ijari", instructions="계약 전 집·가게 자리의 가격 적정성과 입지를 공공데이터로 검증합니다.")


# ---------- 순수 계산 (재현성의 핵심: 같은 입력이면 같은 결과) ----------

def to_int(s) -> int:
    s = str(s or "").replace(",", "").strip()
    return int(float(s)) if s else 0


def monthly_equiv(deposit: float, monthly: float, rate: float) -> float:
    """보증금을 월세로 환산한 월 부담액(만원)."""
    return monthly + deposit * rate / 12


def judge(target_per_m2: float, comps_per_m2: list[float]) -> dict:
    if len(comps_per_m2) < MIN_COMPS:
        return {"판정": "판정 불가", "사유": f"비교 거래가 {len(comps_per_m2)}건뿐이라 신뢰하기 어려워요"}
    med = statistics.median(comps_per_m2)
    diff = (target_per_m2 - med) / med
    verdict = "비쌈" if diff > BAND else "쌈" if diff < -BAND else "적정"
    return {
        "판정": verdict,
        "시세대비": f"{diff:+.0%}",
        "비교거래수": len(comps_per_m2),
        "주변_㎡당_월부담_중앙값(만원)": round(med, 2),
        "이_매물_㎡당_월부담(만원)": round(target_per_m2, 2),
    }


def pick_comps(rows: list[dict], dong: str, area: float, wolse: bool) -> tuple[list[dict], str]:
    """갱신 계약은 빼고(5% 상한이라 시세보다 낮음), 월세는 월세끼리·전세는 전세끼리 비교.
    같은 동·비슷한 면적(±30%) 우선, 부족하면 시군구 전체로 넓힘."""
    similar = [r for r in rows if not r["renew"] and (r["monthly"] > 0) == wolse
               and r["area"] > 0 and abs(r["area"] - area) / area <= 0.3]
    same_dong = [r for r in similar if r["dong"] == dong]
    if len(same_dong) >= MIN_COMPS:
        return same_dong, f"{dong} 비슷한 면적"
    return similar, "같은 시군구 비슷한 면적"


def parse_rent_xml(text: str) -> list[dict]:
    root = ET.fromstring(text)
    code = root.findtext(".//resultCode")
    if code not in (None, "00", "000"):
        raise RuntimeError(f"실거래가 API 오류 {code}: {root.findtext('.//resultMsg')}")
    rows = []
    for it in root.iter("item"):
        area = it.findtext("excluUseAr") or it.findtext("totalFloorAr") or "0"
        rows.append({
            "dong": (it.findtext("umdNm") or "").strip(),
            "deposit": to_int(it.findtext("deposit")),
            "monthly": to_int(it.findtext("monthlyRent")),
            "area": float(area),
            "renew": (it.findtext("contractType") or "").strip() == "갱신",
        })
    return rows


def recent_months(n: int, base: str | None) -> list[str]:
    """base(YYYYMM)부터 거꾸로 n개월. base가 없으면 지난달부터(이번 달은 신고가 거의 안 들어옴)."""
    t = date.today()
    y, m = (int(base[:4]), int(base[4:])) if base else ((t.year - 1, 12) if t.month == 1 else (t.year, t.month - 1))
    out = []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def km(x1, y1, x2, y2) -> float:
    lat1, lat2 = math.radians(float(y1)), math.radians(float(y2))
    dlat, dlon = lat2 - lat1, math.radians(float(x2) - float(x1))
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return round(6371 * 2 * math.asin(math.sqrt(a)), 2)


# ---------- 외부 API ----------

def get(url: str, params: dict, headers: dict | None = None) -> httpx.Response:
    """일시 오류에 대비해 최대 3번 시도."""
    for i in range(3):
        try:
            r = httpx.get(url, params=params, headers=headers, timeout=15)
            r.raise_for_status()
            return r
        except httpx.HTTPError:
            if i == 2:
                raise
            time.sleep(0.5)


def kakao(path: str, **params) -> dict:
    return get(f"{KAKAO}/{path}", params,
               {"Authorization": f"KakaoAK {os.environ['KAKAO_REST_KEY']}"}).json()


def geocode(query: str) -> dict | None:
    docs = kakao("search/address.json", query=query)["documents"]
    if docs and docs[0].get("address"):
        a = docs[0]["address"]
        return {"x": a["x"], "y": a["y"], "b_code": a["b_code"], "dong": a["region_3depth_name"],
                "주소": docs[0]["address_name"]}  # 도로명으로 넣으면 도로명 그대로 돌려줌
    docs = kakao("search/keyword.json", query=query)["documents"]  # 회사명·역 이름도 허용
    return {"x": docs[0]["x"], "y": docs[0]["y"], "주소": docs[0]["address_name"]} if docs else None


def count_near(x, y, radius: int, category: str | None = None, query: str | None = None) -> dict:
    if category:
        j = kakao("search/category.json", category_group_code=category, x=x, y=y, radius=radius, sort="distance")
    else:
        j = kakao("search/keyword.json", query=query, x=x, y=y, radius=radius, sort="distance")
    docs = j["documents"]
    return {"개수": j["meta"]["total_count"],
            "가장가까운곳": f"{docs[0]['place_name']} {docs[0]['distance']}m" if docs else None}


# ponytail: 컨테이너가 떠 있는 동안 같은 지역·월은 다시 부르지 않음. 같은 입력이면 같은 결과가 나오게 하는 장치이기도 함
@lru_cache(maxsize=512)
def rent_month(lawd: str, house_type: str, ym: str) -> tuple[dict, ...]:
    rows = []
    for page in range(1, 11):  # 한 달 1000건 넘는 지역(강남 아파트 등)은 다음 페이지까지
        got = parse_rent_xml(get(f"{MOLIT}/{RENT_API[house_type]}", {
            "serviceKey": os.environ["DATA_GO_KR_KEY"], "LAWD_CD": lawd, "DEAL_YMD": ym,
            "pageNo": page, "numOfRows": PAGE}).text)
        rows += got
        if len(got) < PAGE:
            break
    return tuple(rows)


def rent_rows(lawd: str, house_type: str, months: list[str]) -> list[dict]:
    with ThreadPoolExecutor(len(months)) as ex:
        return [r for rows in ex.map(lambda ym: rent_month(lawd, house_type, ym), months) for r in rows]


def stores_near(x, y, radius: int) -> tuple[list[dict], str]:
    """반경 내 점포 전부와 데이터 기준 연월."""
    items, ym = [], ""
    for page in range(1, 11):  # 상권이 큰 곳은 300m 안에도 1000곳이 넘음
        j = get(f"{SBIZ}/storeListInRadius", {
            "serviceKey": os.environ["DATA_GO_KR_KEY"], "radius": radius, "cx": x, "cy": y,
            "type": "json", "numOfRows": PAGE, "pageNo": page}).json()
        ym = (j.get("header") or {}).get("stdrYm", ym)
        got = (j.get("body") or {}).get("items") or []
        items += got
        if len(got) < PAGE:
            break
    return items, ym


def check_inputs(deposit, monthly, area):
    if deposit < 0 or monthly < 0 or area <= 0:
        return {"error": "보증금·월세는 0 이상, 면적은 0보다 큰 숫자로 입력해 주세요."}
    return None


# ---------- MCP 도구 ----------

Address = Annotated[str, Field(description="도로명 또는 지번 주소. 예: 서울 마포구 망원동 413-10")]
Deposit = Annotated[float, Field(description="보증금, 만원 단위. 1000만 원이면 1000")]
Monthly = Annotated[float, Field(description="월세, 만원 단위. 전세면 0")]
Area = Annotated[float, Field(description="전용면적 ㎡. 평으로 들었으면 3.3058을 곱해서 넣는다")]


@mcp.tool()
def check_home(address: Address, deposit_manwon: Deposit, monthly_manwon: Monthly, area_m2: Area,
               house_type: Annotated[Literal["원룸", "빌라", "오피스텔", "아파트"], Field(
                   description="원룸=단독·다가구 주택, 빌라=연립·다세대. 원룸형 오피스텔은 오피스텔")] = "원룸",
               workplace: Annotated[str | None, Field(description="직장·학교 주소나 이름(선택)")] = None) -> dict:
    """살 집(전세·월세) 검증. 주변 실거래가와 비교해 적정/비쌈/쌈을 판정하고 반경 500m 생활시설과 직장까지 거리를 알려 준다."""
    if err := check_inputs(deposit_manwon, monthly_manwon, area_m2):
        return err
    try:
        loc = geocode(address)
        if not loc or "b_code" not in loc:
            return {"error": "주소를 찾지 못했어요. 도로명이나 지번 주소로 다시 입력해 주세요."}
        rate = float(os.environ.get("CONVERSION_RATE", 0.05))
        months = recent_months(MONTHS, os.environ.get("BASE_YM"))
        wolse = monthly_manwon > 0
        comps, scope = pick_comps(rent_rows(loc["b_code"][:5], house_type, months), loc["dong"], area_m2, wolse)
        price = judge(monthly_equiv(deposit_manwon, monthly_manwon, rate) / area_m2,
                      [monthly_equiv(c["deposit"], c["monthly"], rate) / c["area"] for c in comps])
        price["비교범위"] = (f"{months[-1][:4]}.{months[-1][4:]}~{months[0][:4]}.{months[0][4:]} "
                         f"{house_type} {'월세' if wolse else '전세'} 신규계약(갱신 제외), {scope}")
        x, y = loc["x"], loc["y"]
        life = {name: count_near(x, y, 500, category=code) for name, code in
                [("지하철역", "SW8"), ("편의점", "CS2"), ("대형마트", "MT1"), ("병원", "HP8"), ("약국", "PM9")]}
        result = {"주소": loc["주소"], "가격": price, "반경500m_생활시설": life,
                  "가정": f"전월세 전환율 {rate:.1%}로 보증금을 월세로 환산", "안내": DISCLAIMER}
        if workplace:
            w = geocode(workplace)
            # ponytail: 직선거리. 대중교통 소요시간은 공개 API가 없어 생략
            result["직장까지_직선거리_km"] = km(x, y, w["x"], w["y"]) if w else "직장 위치를 찾지 못함"
        return result
    except (httpx.HTTPError, RuntimeError, KeyError, ET.ParseError) as e:
        return {"error": f"데이터를 가져오지 못했어요. 잠시 후 다시 시도해 주세요. ({type(e).__name__})"}


@mcp.tool()
def check_shop(address: Address, deposit_manwon: Deposit, monthly_manwon: Monthly, area_m2: Area,
               business: Annotated[str, Field(description="업종 한 단어. 예: 카페, 치킨, 미용실, 편의점")]) -> dict:
    """차릴 가게(상가 임대) 검증. 반경 300m 같은 업종 경쟁 점포 수와 주변 상권 구성, 평당 월세를 알려 준다."""
    if err := check_inputs(deposit_manwon, monthly_manwon, area_m2):
        return err
    try:
        loc = geocode(address)
        if not loc:
            return {"error": "주소를 찾지 못했어요. 도로명이나 지번 주소로 다시 입력해 주세요."}
        x, y = loc["x"], loc["y"]
        stores, ym = stores_near(x, y, 300)
        mid = {}
        for s in stores:
            k = (s.get("indsMclsNm") or "기타").strip()
            mid[k] = mid.get(k, 0) + 1
        same = [s for s in stores if business in (s.get("indsSclsNm") or "") + (s.get("indsMclsNm") or "")]
        return {
            "주소": loc["주소"],
            "경쟁점포": {"반경300m_같은업종(상가정보)": len(same),
                       "반경300m_카카오맵검색": count_near(x, y, 300, query=business)},
            "상권구성": {"반경300m_전체점포": len(stores),
                       "상위업종": sorted(mid.items(), key=lambda kv: (-kv[1], kv[0]))[:5],
                       "상가정보_기준연월": ym},
            "임대료": {"평당_월세(만원)": round(monthly_manwon / (area_m2 / PYEONG), 1),
                     # ponytail: 상가 임대료 적정성 판정은 부동산원 지역 통계 연동 후 추가
                     "판정": "상가는 공개 실거래 임대료가 없어 판정 없이 수치만 제공"},
            "안내": DISCLAIMER,
        }
    except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
        return {"error": f"데이터를 가져오지 못했어요. 잠시 후 다시 시도해 주세요. ({type(e).__name__})"}


if __name__ == "__main__":
    if sys.argv[1:] == ["http"]:
        # 빌더 Git 소스 빌드 규격: Streamable HTTP, 컨테이너 포트 8000(8080 금지), 경로 /mcp
        mcp.run("streamable-http", host="0.0.0.0", port=8000, stateless_http=True, json_response=True)
    else:
        mcp.run()
