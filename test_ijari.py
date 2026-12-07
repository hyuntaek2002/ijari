from ijari import judge, monthly_equiv, parse_rent_xml, pick_comps, recent_months

# 실제 국토부 응답 형식(2026.12 확인): 금액에 쉼표, 단독다가구는 totalFloorAr, contractType 신규/갱신
XML = """<response><header><resultCode>000</resultCode></header><body><items>
<item><umdNm> 망원동</umdNm><deposit>1,000</deposit><monthlyRent>60</monthlyRent><excluUseAr>20.5</excluUseAr><contractType>신규</contractType></item>
<item><umdNm>망원동</umdNm><deposit>20,000</deposit><monthlyRent>0</monthlyRent><totalFloorAr>33</totalFloorAr><contractType>갱신</contractType></item>
</items></body></response>"""

rows = parse_rent_xml(XML)
assert rows[0] == {"dong": "망원동", "deposit": 1000, "monthly": 60, "area": 20.5, "renew": False}
assert rows[1]["area"] == 33 and rows[1]["monthly"] == 0 and rows[1]["renew"]

assert monthly_equiv(1200, 50, 0.05) == 55

comps = [3.0] * 10
assert judge(3.0, comps)["판정"] == "적정"
assert judge(3.5, comps)["판정"] == "비쌈"
assert judge(2.5, comps)["판정"] == "쌈"
assert judge(3.0, [3.0] * 4)["판정"] == "판정 불가"

row = {"dong": "망원동", "area": 20.0, "monthly": 50, "renew": False}
near = [row] * 5
far = [{**row, "dong": "합정동"}] * 5
assert pick_comps(near + far, "망원동", 21, True)[1].startswith("망원동")
assert pick_comps(near[:2] + far, "망원동", 21, True) == (near[:2] + far, "같은 시군구 비슷한 면적")
# 갱신 계약과 전세 거래는 월세 비교군에서 빠짐
renew = [{**row, "renew": True}] * 5
jeonse = [{**row, "monthly": 0}] * 5
assert pick_comps(renew + jeonse, "망원동", 21, True)[0] == []
assert len(pick_comps(renew + jeonse, "망원동", 21, False)[0]) == 5

assert recent_months(3, "202602") == ["202602", "202601", "202512"]
print("ok")
