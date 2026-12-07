from ijari import judge, monthly_equiv, parse_rent_xml, pick_comps, recent_months

XML = """<response><header><resultCode>000</resultCode></header><body><items>
<item><umdNm> 망원동</umdNm><deposit>1,000</deposit><monthlyRent>60</monthlyRent><excluUseAr>20.5</excluUseAr></item>
<item><umdNm>망원동</umdNm><deposit>20,000</deposit><monthlyRent>0</monthlyRent><totalFloorAr>33</totalFloorAr></item>
</items></body></response>"""

rows = parse_rent_xml(XML)
assert rows[0] == {"dong": "망원동", "deposit": 1000, "monthly": 60, "area": 20.5}
assert rows[1]["area"] == 33 and rows[1]["monthly"] == 0

assert monthly_equiv(1200, 50, 0.05) == 55

comps = [3.0] * 10
assert judge(3.0, comps)["판정"] == "적정"
assert judge(3.5, comps)["판정"] == "비쌈"
assert judge(2.5, comps)["판정"] == "쌈"
assert judge(3.0, [3.0] * 4)["판정"] == "판정 불가"

near = [{"dong": "망원동", "area": 20.0}] * 5
far = [{"dong": "합정동", "area": 20.0}] * 5
assert pick_comps(near + far, "망원동", 21)[1].startswith("망원동")
assert pick_comps(near[:2] + far, "망원동", 21) == (near[:2] + far, "같은 시군구 비슷한 면적")

assert recent_months(3, "202602") == ["202602", "202601", "202512"]
print("ok")
