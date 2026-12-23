"""Bookkeeping tests: Android (ai-client-bookkeeping-android) semantics."""
import json
import unittest

from core import bookkeeping as bk


def msg(local_id, text, kind="text", time_str="2026-12-20 10:00:00"):
    return {"shard": 0, "local_id": local_id, "server_id": str(local_id),
            "time_str": time_str, "sender": "客户", "is_sender": False,
            "text": text, "kind": kind}


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def ai_opener(items, issues=None):
    def opener(request, timeout):
        reply = {"choices": [{"message": {"content": json.dumps(
            {"items": items, "issues": issues or []})}}]}
        return FakeResponse(json.dumps(reply).encode())
    return opener


def state_with_car():
    state = bk.normalize_state(None)
    wheel = bk.save_product(state, {"name": "轮子"})["id"]
    steer = bk.save_product(state, {"name": "方向盘"})["id"]
    bk.save_product(state, {"name": "汽车", "kind": "package",
                            "includes": [wheel, steer]})
    return state, wheel


class SourceKindTest(unittest.TestCase):
    def test_image_bill_records_source_kind(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "ai",
                    "api_key": "test"}
        opener = ai_opener([{"product": "1", "amount": 35, "region": "mo",
                             "source_message_id": "0:7:7"}])
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(7, "", kind="image")], settings,
            image_urls={"0:7:7": "data:image/jpeg;base64,x"},
            opener=opener, products=state["products"])
        self.assertEqual(datas[0]["source_kind"], "image")


class SeedTest(unittest.TestCase):
    def test_mark_six_products_seeded_once(self):
        state = bk.normalize_state(None)
        names = [p["name"] for p in state["products"]]
        self.assertGreater(len(names), 140)
        horse = bk.product_by_name(state["products"], "马")
        included = [bk.product_by_id(state["products"], i)["name"]
                    for i in horse["includes"]]
        self.assertEqual(included, ["1", "13", "25", "37", "49"])
        wave = bk.product_by_name(state["products"], "红波")
        bk.delete_product(state, wave["id"])
        bk.delete_product(state, horse["id"])
        again = bk.normalize_state(state)
        self.assertIsNone(bk.product_by_name(again["products"], "马"))
        self.assertIsNone(bk.product_by_name(again["products"], "红波"))


class ShorthandTest(unittest.TestCase):
    def test_quote_list_number_is_price(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "汽车10，轮子20")], settings,
            products=state["products"])
        # 汽车 is a package of 2: 2*10=20; 轮子 single: 20.
        self.assertEqual([(i["name"], i["amount"]) for i in datas[0]["items"]],
                         [("汽车", 20), ("轮子", 20)])
        self.assertEqual(datas[0]["items"][0]["unit_price"], 10)
        self.assertEqual(datas[0]["items"][0]["count"], 2)

    def test_numeric_product_and_zodiac_alias(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "local"}
        for text, expected in (("1 35", [("1", 35)]), ("1-35", [("1", 35)]),
                               ("1号35", [("1", 35)]), ("A35", [("马", 175)])):
            datas, _ = bk.analyze_messages("customer", "张三", [msg(1, text)],
                                           settings, products=state["products"])
            self.assertEqual([(i["name"], i["amount"]) for i in datas[0]["items"]],
                             expected, text)

        flat = bk.shorthand_items(
            msg(2, "平特马100  平猪100"), state["products"])
        self.assertEqual([(item["name"], item["amount"]) for item in flat],
                         [("平特马", 100), ("平特猪", 100)])

    def test_mark_six_zero_padding_and_group_price(self):
        state = bk.normalize_state(None)
        products = state["products"]
        one = bk.shorthand_items(msg(1, "０１-35"), products)
        self.assertEqual([(item["name"], item["amount"]) for item in one],
                         [("1", 35)])

        group = bk.shorthand_items(msg(2, "01、13、49×20"), products)
        self.assertEqual([(item["name"], item["amount"]) for item in group],
                         [("1", 20), ("13", 20), ("49", 20)])

    def test_region_from_message(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "澳门 轮子20"), msg(2, "轮子20 香港")],
            settings, products=state["products"], default_region="hk")
        self.assertEqual([d["region"] for d in datas], ["mo", "hk"])


class SpecialProductTest(unittest.TestCase):
    def test_special_inside_package_only_multiplies_that_one(self):
        state, wheel = state_with_car()
        state["settings"].update(special_product_id_hk=wheel, special_qty=-2)
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages("customer", "张三", [msg(1, "汽车35")],
                                       settings, products=state["products"],
                                       default_region="hk")
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        bills, _ = bk.record_bills(state, contact, datas)
        public = bk.public_bill(bills[0], state["settings"], state["products"])
        # 轮子 35*-2 + 方向盘 35 = -35; formula shown on the included row.
        self.assertEqual(public["total"], -35)
        self.assertTrue(public["items"][0]["involves_special"])
        self.assertEqual(public["items"][0]["calc"], "—")

    def test_special_product_itself_and_region_scope(self):
        state, wheel = state_with_car()
        state["settings"].update(special_product_id_hk=wheel, special_qty=-2)
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "customer", "张三",
            [msg(1, "轮子35"), msg(2, "澳门 轮子35")], settings,
            products=state["products"], default_region="hk")
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        bills, _ = bk.record_bills(state, contact, datas)
        totals = [bk.public_bill(b, state["settings"], state["products"])["total"]
                  for b in bills]
        self.assertEqual(totals, [-70, 35])  # Macau bill unaffected
        calc = bk.public_bill(bills[0], state["settings"],
                              state["products"])["items"][0]["calc"]
        self.assertEqual(calc, "35*-2")

    def test_changing_qty_recalculates_old_bills(self):
        state, wheel = state_with_car()
        state["settings"].update(special_product_id_hk=wheel, special_qty=1)
        item = bk.make_bill_item(state["products"], "轮子", 35)
        bill = {"region": "hk", "items": [item], "issues": []}
        self.assertEqual(bk.bill_total(state["settings"], state["products"], bill), 35)
        state["settings"]["special_qty"] = 3
        self.assertEqual(bk.bill_total(state["settings"], state["products"], bill), 105)


class RecognitionTest(unittest.TestCase):
    def test_mark_six_numbers_are_normalized_and_range_checked(self):
        state = bk.normalize_state(None)
        items, issues = bk._finish_items(state["products"], [
            {"product": "０１", "amount": 20},
            {"product": "49号", "amount": 30},
            {"product": "00", "amount": 10},
            {"product": "50", "amount": 15},
        ], [])
        self.assertEqual([(item["name"], item["amount"]) for item in items],
                         [("1", 20), ("49", 30)])
        self.assertEqual([issue["label"] for issue in issues], ["00", "50"])
        self.assertTrue(all("01至49" in issue["reason"] for issue in issues))

    def test_mark_six_rules_use_configured_zodiac_packages(self):
        state = bk.normalize_state(None)
        prompt = bk.build_prompt(state["settings"], state["products"])
        self.assertIn("01/０１记为产品1", prompt)
        self.assertIn("按民间注单原样区分号码、生肖、平特/平肖、波色、大小单双、连码", prompt)
        self.assertIn("49属于“单”和“合数单”", prompt)
        self.assertIn("号码组后缀×价格", prompt)
        self.assertIn("生肖按下方产品设置里的套餐及其包含号码识别", prompt)
        self.assertIn("地支别名子", prompt)
        self.assertIn("同一号码或生肖在不同消息、不同账单里的金额可以不同", prompt)
        self.assertIn("1133", prompt)
        self.assertIn("马(别名A，地支别名午)=套餐[1,13,25,37,49]", prompt)

    def test_folk_play_aliases_are_kept_separate_from_zodiac(self):
        state = bk.normalize_state(None)
        products = state["products"]
        for raw, expected in (("平猪", "平特猪"), ("平特猪", "平特猪"),
                              ("平肖猪", "平特猪"), ("绿", "绿波"),
                              ("绿波色", "绿波"), ("大雙", "大双"),
                              ("紅波", "红波")):
            self.assertEqual(bk.mark_six_product_name(products, raw), expected)

        self.assertEqual(bk.mark_six_product_name(products, "猪"), "猪")

    def test_folk_play_packages_have_expected_number_sets(self):
        state = bk.normalize_state(None)
        products = state["products"]

        def package_numbers(name):
            product = bk.product_by_name(products, name)
            self.assertIsNotNone(product, name)
            self.assertEqual(product["kind"], "package")
            return [bk.product_by_id(products, product_id)["name"]
                    for product_id in product["includes"]]

        self.assertEqual(package_numbers("平特马"), package_numbers("马"))
        self.assertEqual(package_numbers("平特猪"), package_numbers("猪"))
        self.assertEqual(package_numbers("蛇"), ["2", "14", "26", "38"])
        self.assertEqual(package_numbers("平特8尾"), ["8", "18", "28", "38", "48"])
        flat = bk.make_bill_item(products, "平特马", 100)
        self.assertEqual(flat["amount"], 100)
        self.assertEqual(flat["kind"], "flat_quote")
        self.assertEqual(flat["includes"], [])
        self.assertEqual(bk.plain_amount(flat), 100)
        flat_tail = bk.make_bill_item(products, "平特8尾", 120)
        self.assertEqual(bk.bill_total(state["settings"], products, {
            "role": "customer", "region": "mo", "items": [flat_tail]}), 120)
        self.assertEqual(package_numbers("红波"),
                         [str(n) for n in bk.FOLK_WAVE_NUMBERS["红波"]])
        self.assertEqual(package_numbers("蓝波"),
                         [str(n) for n in bk.FOLK_WAVE_NUMBERS["蓝波"]])
        self.assertEqual(package_numbers("绿波"),
                         [str(n) for n in bk.FOLK_WAVE_NUMBERS["绿波"]])
        self.assertEqual(package_numbers("大双"),
                         [str(n) for n in range(26, 49, 2)])
        self.assertEqual(package_numbers("和码49"), ["49"])
        self.assertEqual(package_numbers("单"),
                         [str(n) for n in range(1, 50, 2)])
        self.assertEqual(set(package_numbers("后肖")), {
            str(number) for zodiac in "马羊猴鸡狗猪"
            for number in map(int, package_numbers(zodiac))})

    def test_number_packages_seeded_with_user_tables(self):
        state = bk.normalize_state(None)
        products = state["products"]
        self.assertEqual(state["settings"]["folk_packages_revision"], 3)

        def numbers(name):
            product = bk.product_by_name(products, name)
            self.assertIsNotNone(product, name)
            self.assertEqual(product["kind"], "package")
            return [int(bk.product_by_id(products, pid)["name"])
                    for pid in product["includes"]]

        self.assertEqual(numbers("0头"), list(range(1, 10)))
        self.assertEqual(numbers("2头"), list(range(20, 30)))
        self.assertEqual(numbers("4头"), list(range(40, 50)))
        self.assertEqual(numbers("0尾"), [10, 20, 30, 40])
        self.assertEqual(numbers("8尾"), [8, 18, 28, 38, 48])
        self.assertEqual(numbers("尾小"),
                         [n for n in range(1, 50) if n % 10 <= 4])
        self.assertEqual(numbers("尾大"),
                         [n for n in range(1, 50) if n % 10 >= 5])
        self.assertEqual(len(numbers("尾大")), 25)
        self.assertEqual(numbers("合单"),
                         [1, 3, 5, 7, 9, 10, 12, 14, 16, 18, 21, 23, 25,
                          27, 29, 30, 32, 34, 36, 38, 41, 43, 45, 47, 49])
        self.assertEqual(numbers("合双"),
                         [2, 4, 6, 8, 11, 13, 15, 17, 19, 20, 22, 24, 26,
                          28, 31, 33, 35, 37, 39, 40, 42, 44, 46, 48])
        self.assertEqual(numbers("0合尾"), [19, 28, 37, 46])
        self.assertEqual(numbers("3合尾"), [3, 12, 21, 30, 49])
        self.assertEqual(numbers("9合尾"), [9, 18, 27, 36, 45])
        for name, expected in bk.NUMBER_PACKAGES.items():
            self.assertEqual(numbers(name), list(expected), name)

    def test_number_packages_migrate_old_state_without_overwriting(self):
        state = bk.normalize_state(None)
        # Simulate a pre-revision-3 user who already made their own 2头
        # and deleted nothing else: upgrade adds the rest, keeps theirs,
        # and a later deletion is not re-seeded.
        state["products"] = [p for p in state["products"]
                             if p["name"] not in bk.NUMBER_PACKAGES]
        mine = bk.normalize_product({"name": "2头", "kind": "package",
                                     "includes": []})
        state["products"].append(mine)
        state["settings"]["folk_packages_revision"] = 2
        bk.seed_products(state)
        self.assertEqual(state["settings"]["folk_packages_revision"], 3)
        self.assertIs(bk.product_by_name(state["products"], "2头"), mine)
        self.assertEqual(mine["includes"], [])
        self.assertIsNotNone(bk.product_by_name(state["products"], "尾大"))
        state["products"] = [p for p in state["products"]
                             if p["name"] != "尾大"]
        bk.seed_products(state)
        self.assertIsNone(bk.product_by_name(state["products"], "尾大"))

    def test_number_package_recognition_examples(self):
        state = bk.normalize_state(None)
        products = state["products"]
        cases = {
            "2头x10": [("2头", 10, 100)],
            "二头10": [("2头", 10, 100)],
            "8尾各5": [("8尾", 5, 25)],
            "八尾5": [("8尾", 5, 25)],
            "尾大5": [("尾大", 5, 125)],
            "尾小x5": [("尾小", 5, 120)],
            "合单x5": [("合单", 5, 125)],
            "合双10": [("合双", 10, 240)],
            "3合尾10": [("3合尾", 10, 50)],
            "0合尾各5": [("0合尾", 5, 20)],
            "2头3头各10": [("2头", 10, 100), ("3头", 10, 100)],
            "尾大合单各5": [("尾大", 5, 125), ("合单", 5, 125)],
            "2头x10 8尾x5": [("2头", 10, 100), ("8尾", 5, 25)],
        }
        for text, expected in cases.items():
            msg = {"kind": "text", "text": text, "id": "m1"}
            raw = bk.deterministic_raw_items(msg, products)
            self.assertEqual(
                [(r["product"], r["amount"]) for r in raw],
                [(name, amount) for name, amount, _ in expected], text)
            items = [bk.make_bill_item(products, r["product"], r["amount"])
                     for r in raw]
            self.assertEqual([bk.plain_amount(i) for i in items],
                             [total for _, _, total in expected], text)
            self.assertTrue(bk.looks_like_bill(msg), text)
        prompt = bk.build_prompt(state["settings"], products)
        self.assertIn("2头x10", prompt)
        self.assertIn("0合尾", prompt)

    def test_number_package_not_confused_with_number_product(self):
        state = bk.normalize_state(None)
        products = state["products"]
        for text, expected in (("28x30", [("28", 30)]),
                               ("6号90", [("6", 90)]),
                               ("2 35", [("2", 35)])):
            raw = bk.deterministic_raw_items(
                {"kind": "text", "text": text, "id": "m1"}, products)
            self.assertEqual([(r["product"], r["amount"]) for r in raw],
                             expected, text)
        self.assertEqual(bk.mark_six_product_name(products, "二头"), "2头")
        self.assertEqual(bk.mark_six_product_name(products, "合單"), "合单")
        self.assertEqual(bk.mark_six_product_name(products, "平特8尾"),
                         "平特8尾")

    def test_unique_adjustment_inside_number_package(self):
        state = bk.normalize_state(None)
        products = state["products"]
        special = bk.product_by_name(products, "25")
        state["settings"]["special_products"] = [
            {"product_id": special["id"], "region": "mo",
             "kind": "special", "qty": -2}]
        bill = {"region": "mo", "issues": [],
                "items": [bk.make_bill_item(products, "2头", 10)]}
        self.assertEqual(bk.plain_bill_total(bill), 100)
        adjustments = bk.unique_adjustments(
            state["settings"], products, bill)
        self.assertEqual([(a["product"], a["delta"]) for a in adjustments],
                         [("25", -30)])
        self.assertEqual(
            bk.bill_total(state["settings"], products, bill), 70)

    def test_legacy_package_rules_without_shipped_slip_data(self):
        # Generic package rules still migrate; no real slip text is
        # baked into the code to auto-fill old bills.
        state = bk.normalize_state(None)
        single = bk.product_by_name(state["products"], "单")
        odd_count = len(single["includes"])
        bk.seed_products(state)
        self.assertEqual(len(single["includes"]), odd_count)
        bills = [{"id": "b1", "role": "customer",
                  "source_text": "虚构示例各5",
                  "source_message_ids": ["m1"], "items": [], "issues": []}]
        state = bk.normalize_state({"bills": bills})
        self.assertEqual(state["bills"][0]["items"], [])
        self.assertFalse(state["bills"][0].get("confirmed"))

    def test_confirmed_correction_becomes_a_recognition_example(self):
        state = bk.normalize_state(None)
        items, issues = bk._finish_items(state["products"], [
            {"product": "平猪", "amount": 10},
        ], [])
        bill = {"source_text": "平猪各10", "items": items, "issues": issues}
        self.assertTrue(bk.learn_from_correction(state, bill))
        prompt = bk.build_prompt(state["settings"], state["products"],
                                 state["learning_examples"])
        self.assertIn("原文「平猪各10」", prompt)
        self.assertIn("平特猪（该例报价10）", prompt)

        bill["issues"] = [{"label": "不确定", "reason": "需要确认"}]
        self.assertFalse(bk.learn_from_correction(state, bill))

    def test_earthly_branches_map_only_to_configured_zodiac_packages(self):
        state = bk.normalize_state(None)
        products = state["products"]
        for branch, zodiac in bk.EARTHLY_BRANCH_TO_ZODIAC.items():
            items, issues = bk._finish_items(
                products, [{"product": branch, "amount": 5}], [])
            self.assertEqual([item["name"] for item in items], [zodiac])
            self.assertEqual(items[0]["kind"], "package")
            self.assertEqual(issues, [])

    def test_catalog_only_and_problems(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "api_key": "sk-x"}
        opener = ai_opener([
            {"product": "轮子", "amount": 20, "source_message_id": "0:1:1"},
            {"product": "飞机", "amount": 99, "source_message_id": "0:1:1"},
            {"product": "方向盘", "amount": None, "uncertain": True,
             "reason": "看不清", "source_message_id": "0:1:1"},
        ])
        datas, _ = bk.analyze_messages("customer", "张三", [msg(1, "随便聊聊")],
                                       settings, opener=opener,
                                       products=state["products"])
        self.assertEqual([i["name"] for i in datas[0]["items"]], ["轮子", "方向盘"])
        self.assertIn("不在产品列表", datas[0]["issues"][0]["reason"])
        self.assertIn("看不清", datas[0]["items"][1]["problem"])
        self.assertIn("缺金额", datas[0]["items"][1]["problem"])

    def test_shorthand_survives_ai_returning_nothing(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "api_key": "sk-x"}
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "汽车10，轮子20")], settings,
            opener=ai_opener([]), products=state["products"])
        self.assertEqual([i["name"] for i in datas[0]["items"]], ["汽车", "轮子"])

    def test_rerecognition_replaces_but_keeps_void_and_edited(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "analysis_mode": "local"}
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        datas, _ = bk.analyze_messages("customer", "张三", [msg(1, "轮子20")],
                                       settings, products=state["products"])
        bills, _ = bk.record_bills(state, contact, datas)
        bills[0]["void"] = True
        datas, _ = bk.analyze_messages("customer", "张三", [msg(1, "轮子25")],
                                       settings, products=state["products"])
        recorded, skipped = bk.record_bills(state, contact, datas)
        self.assertEqual((len(recorded), skipped), (0, 1))
        self.assertEqual(state["bills"][0]["items"][0]["amount"], 20)


class ReconcileTest(unittest.TestCase):
    def test_ledger_data_text_diff_by_region(self):
        state, _ = state_with_car()
        settings = {**state["settings"], "analysis_mode": "local",
                    "bookkeeping_date": "2026-12-20"}
        state["settings"].update(settings)
        customer = bk.add_contact(state, "customer", "s1", "张三", "scope")
        supplier = bk.add_contact(state, "supplier", "s2", "李四", "scope")
        for contact, text in ((customer, "汽车35"), (supplier, "轮子35，方向盘30")):
            datas, _ = bk.analyze_messages(contact["role"], contact["display"],
                                           [msg(1, text)], settings,
                                           products=state["products"])
            bk.record_bills(state, contact, datas)
        text = bk.ledger_data_text(state, "2026-12-20")
        self.assertIn("澳门：客户总数 ¥70，供应商总数 ¥65，差值（客户-供应商）¥5", text)
        self.assertIn("方向盘 单价¥35", text)
        self.assertIn("←有差异", text)
        summary = bk.ledger_summary(state["bills"], state["settings"],
                                    state["products"], "2026-12-20")
        self.assertEqual(summary["diff"], 5)


class ProductTest(unittest.TestCase):
    def test_unique_name_and_rename_syncs_bills(self):
        state, _ = state_with_car()
        with self.assertRaises(ValueError):
            bk.save_product(state, {"name": "轮子"})
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages("customer", "张三", [msg(1, "轮子20")],
                                       settings, products=state["products"])
        bk.record_bills(state, contact, datas)
        wheel = bk.product_by_name(state["products"], "轮子")
        bk.save_product(state, {**wheel, "name": "车轮"})
        self.assertEqual(state["bills"][0]["items"][0]["name"], "车轮")



class SingleCallTest(unittest.TestCase):
    def test_single_call_all_messages_images_and_ai_region(self):
        calls = []
        def opener(request, timeout=0):
            import json as _json
            calls.append(_json.loads(request.data))
            return FakeResponse(_json.dumps({"choices": [{"message": {"content": _json.dumps({
                "items": [
                    {"product": "1", "amount": 35, "region": "mo",
                     "source_message_id": "0:1:1"},
                    {"product": "2", "amount": 40, "region": "hk",
                     "source_message_id": "0:3:3"}],
                "issues": []})}}]}).encode())
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        messages = [msg(1, "1 35"), msg(2, "", kind="image"), msg(3, "香港 2 40")]
        datas, info = bk.analyze_messages(
            "customer", "张三", messages, settings,
            {"0:2:2": "data:image/png;base64,AAAA"},
            products=state["products"], opener=opener)
        self.assertEqual(len(calls), 2)  # one batch call + completeness retry for the image
        content = calls[0]["messages"][1]["content"]
        kinds = [part["type"] for part in content]
        self.assertIn("image_url", kinds)
        # image sits right after its own message line
        img_at = kinds.index("image_url")
        self.assertIn("[0:2:2]", content[img_at - 1]["text"])
        self.assertEqual(info["images"], 2)  # batch + completeness retry
        self.assertEqual(info["batches"], 1)
        regions = {d["source_text"]: d["region"] for d in datas}
        self.assertEqual(regions["1 35"], "mo")      # default Macau
        self.assertEqual(regions["香港 2 40"], "hk")  # mentioned in chat

    def test_supplement_resends_original_image(self):
        # A bill from a handwritten photo: supplement re-recognition must
        # send the photo again together with the supplement text.
        calls = []
        def opener(request, timeout=0):
            import json as _json
            calls.append(_json.loads(request.data))
            return FakeResponse(_json.dumps({"choices": [{"message": {"content": _json.dumps({
                "items": [{"product": "12", "amount": 10, "region": "mo",
                           "source_message_id": "0:2:2"}],
                "issues": []})}}]}).encode())
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(2, "", kind="image")], settings,
            {"0:2:2": "data:image/png;base64,AAAA"},
            products=state["products"], opener=opener,
            extra_text="补充说明：12号改10")
        content = calls[0]["messages"][1]["content"]
        self.assertIn("image_url", [part["type"] for part in content])
        self.assertIn("补充说明：12号改10", content[-1]["text"])
        self.assertEqual(datas[0]["items"][0]["amount"], 10)
        self.assertEqual(datas[0]["region"], "mo")



class PlainVsFinalTest(unittest.TestCase):
    def test_plain_ignores_special_qty_but_marks_match(self):
        state, wheel = state_with_car()
        state["settings"].update(special_product_id_mo=wheel, special_qty=-2)
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "汽车35，轮子20")], settings,
            products=state["products"])
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        bills, _ = bk.record_bills(state, contact, datas)
        public = bk.public_bill(bills[0], state["settings"], state["products"])
        self.assertEqual(public["plain_total"], 90)   # 2*35 + 20, no qty
        self.assertEqual(public["total"], -75)        # final settlement
        car, wheel_item = public["items"]
        self.assertTrue(car["involves_special_match"])
        self.assertTrue(wheel_item["special_match"])
        self.assertEqual(wheel_item["settlement_label"], "特码")
        self.assertEqual(car["settlement_label"], "")
        self.assertEqual(car["includes"][0]["settlement_label"], "特码")
        self.assertEqual(wheel_item["plain_amount"], 20)




class UniqueAdjustmentTest(unittest.TestCase):
    """结算不覆盖原值：原行保留 + 一条独特调整（-原值 + 原值×数量）。"""

    def _bill(self, items, region="mo"):
        return {"region": region, "items": items, "issues": []}

    def _check(self, state, bill, expected_total):
        settings, products = state["settings"], state["products"]
        adjustments = bk.unique_adjustments(settings, products, bill)
        self.assertEqual(bk.bill_total(settings, products, bill),
                         expected_total)
        self.assertEqual(
            bk.plain_bill_total(bill)
            + sum(a["delta"] for a in adjustments), expected_total)
        return adjustments

    def test_single_special_negative_qty(self):
        state, wheel = state_with_car()
        state["settings"]["special_products"] = [
            {"product_id": wheel, "region": "mo", "kind": "special",
             "qty": -2}]
        bill = self._bill([{"name": "轮子", "product_id": wheel,
                            "amount": 35, "includes": []}])
        (adj,) = self._check(state, bill, -70)
        self.assertEqual((adj["original"], adj["unique_value"],
                          adj["delta"], adj["kind"]), (35, -70, -105, "特价"))
        self.assertEqual(adj["text"],
                         "独特调整（特价）：-35 + 35×-2=-70 → -105")
        public = bk.public_bill(bill, state["settings"], state["products"])
        self.assertEqual(public["items"][0]["plain_amount"], 35)
        self.assertEqual(public["items"][0]["unique_adjustments"][0]["delta"],
                         -105)

    def test_multiple_flat_each_own_adjustment(self):
        state, wheel = state_with_car()
        steer = next(p["id"] for p in state["products"]
                     if p["name"] == "方向盘")
        state["settings"]["special_products"] = [
            {"product_id": wheel, "region": "mo", "kind": "flat", "qty": 3},
            {"product_id": steer, "region": "mo", "kind": "flat", "qty": -1}]
        bill = self._bill([
            {"name": "轮子", "product_id": wheel, "amount": 20,
             "includes": []},
            {"name": "方向盘", "product_id": steer, "amount": 30,
             "includes": []}])
        adjustments = self._check(state, bill, 20 * 3 + 30 * -1)
        self.assertEqual([a["kind"] for a in adjustments], ["平价", "平价"])
        self.assertEqual([a["delta"] for a in adjustments], [40, -60])

    def test_package_included_hits(self):
        state, wheel = state_with_car()
        steer = next(p["id"] for p in state["products"]
                     if p["name"] == "方向盘")
        car = next(p["id"] for p in state["products"] if p["name"] == "汽车")
        state["settings"]["special_products"] = [
            {"product_id": wheel, "region": "mo", "kind": "special",
             "qty": -2},
            {"product_id": steer, "region": "mo", "kind": "flat", "qty": 3}]
        bill = self._bill([{"name": "汽车", "product_id": car, "amount": 20,
                            "unit_price": 10, "count": 2,
                            "includes": [
                                {"name": "轮子", "product_id": wheel,
                                 "amount": 10},
                                {"name": "方向盘", "product_id": steer,
                                 "amount": 10}]}])
        adjustments = self._check(state, bill, 10 * -2 + 10 * 3)
        self.assertEqual([(a["product"], a["original"], a["delta"])
                          for a in adjustments],
                         [("轮子", 10, -30), ("方向盘", 10, 20)])
        lines = bk._item_calc_lines(state["settings"], state["products"],
                                    bill)
        self.assertEqual(lines[0], "汽车 10×2个=20")
        self.assertIn("  其中轮子 独特调整（特价）：-10 + 10×-2=-20 → -30",
                      lines)
        plain_lines = bk._item_calc_lines(
            state["settings"], state["products"], bill,
            include_unique=False)
        self.assertEqual(plain_lines, ["汽车 10×2个=20"])

    def test_package_itself_unique_and_qty_one_none(self):
        state, wheel = state_with_car()
        car = next(p["id"] for p in state["products"] if p["name"] == "汽车")
        state["settings"]["special_products"] = [
            {"product_id": car, "region": "mo", "kind": "special", "qty": 2},
            {"product_id": wheel, "region": "mo", "kind": "flat", "qty": 1}]
        bill = self._bill([
            {"name": "汽车", "product_id": car, "amount": 20,
             "unit_price": 10, "count": 2,
             "includes": [{"name": "轮子", "product_id": wheel,
                           "amount": 10},
                          {"name": "方向盘", "product_id": "x",
                           "amount": 10}]},
            {"name": "轮子", "product_id": wheel, "amount": 35,
             "includes": []}])
        (adj,) = self._check(state, bill, 20 * 2 + 35)
        self.assertEqual((adj["product"], adj["original"], adj["delta"]),
                         ("汽车", 20, 20))


class MultiSpecialTest(unittest.TestCase):
    def test_multiple_special_products_each_own_qty(self):
        state, wheel = state_with_car()
        steer = next(p["id"] for p in state["products"] if p["name"] == "方向盘")
        state["settings"]["special_products"] = [
            {"product_id": wheel, "region": "mo", "qty": -2},
            {"product_id": steer, "region": "mo", "kind": "flat", "qty": 3},
            {"product_id": wheel, "region": "hk", "kind": "flat", "qty": 1}]
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "汽车10，轮子20，方向盘30")],
            settings, products=state["products"])
        contact = bk.add_contact(state, "customer", "s1", "张三", "scope")
        bills, _ = bk.record_bills(state, contact, datas)
        public = bk.public_bill(bills[0], state["settings"], state["products"])
        # Macau: 汽车内 轮子10*-2 + 方向盘10*3 = 10; 轮子20*-2=-40; 方向盘30*3=90
        self.assertEqual(public["total"], 60)
        self.assertEqual(public["plain_total"], 70)
        car = public["items"][0]
        self.assertEqual([i["special_qty"] for i in car["includes"]], [-2, 3])
        self.assertEqual([i["settlement_label"] for i in car["includes"]], ["特码", "平码"])
        exported = bk.render_bill_html(bills[0], state["settings"], state["products"])
        self.assertIn("轮子 · 特码", exported)
        self.assertIn("方向盘 · 平码", exported)
        hong_kong = bk.public_bill({**bills[0], "region": "hk"},
                                   state["settings"], state["products"])
        _, wheel_item, steer_item = hong_kong["items"]
        self.assertEqual(wheel_item["settlement_label"], "平码")
        self.assertFalse(wheel_item["special"])  # quantity 1 still has a label
        self.assertEqual(steer_item["settlement_label"], "")

    def test_legacy_settings_migrate(self):
        state = bk.normalize_state({"settings": {
            "special_product_id_hk": "p1", "special_product_id_mo": "p2",
            "special_qty": -3}})
        self.assertEqual(state["settings"]["special_products"], [
            {"product_id": "p1", "region": "hk", "kind": "special", "qty": -3},
            {"product_id": "p2", "region": "mo", "kind": "special", "qty": -3}])


if __name__ == "__main__":
    unittest.main()




class SpecialApiAndDuplicateTest(unittest.TestCase):
    def test_apply_special_api_data(self):
        state = bk.normalize_state({})
        result = bk.apply_special_api_data(state, {
            "macau": {"issue": "345", "date": "2026-12-21",
                      "numbers": ["3", "8"], "special": "25"},
            "hong_kong": {"issue": "88", "date": "2026-12-20",
                          "numbers": [1, 2, 3, 4, 5, 6], "special": 49}})
        entries = state["settings"]["special_products"]
        self.assertEqual(len([e for e in entries if e["kind"] == "special"]), 2)
        self.assertEqual(len([e for e in entries
                              if e["region"] == "hk" and e["kind"] == "flat"]), 6)
        self.assertEqual(state["settings"]["special_api_info"]["mo"]["issue"], "345")

    def test_distinct_messages_with_same_bet_are_both_counted(self):
        state = bk.normalize_state({})
        contact = {"id": "c1", "role": "customer", "display": "A",
                   "session": "s", "scope": None}
        def data(mid):
            return {"source_message_ids": [mid], "source_text": "12 35",
                    "date": "2026-12-21", "region": "mo", "issues": [],
                    "items": [{"name": "12", "unit_price": 35, "count": 1,
                               "amount": 35, "includes": []}]}
        recorded, _ = bk.record_bills(state, contact, [data("m1"), data("m2")])
        self.assertFalse(recorded[0].get("dup_suppressed"))
        self.assertFalse(recorded[1].get("dup_suppressed"))
        self.assertEqual(bk.plain_bill_total(recorded[1]), 35)
        self.assertEqual(sum(bk.plain_bill_total(bill) for bill in recorded), 70)

    def test_suppressed_bills_are_excluded_from_reconciliation_details(self):
        state = bk.normalize_state({})
        contact = {"id": "c1", "role": "customer", "display": "A",
                   "session": "s", "scope": None}
        bill = {"id": "b1", "contact_id": "c1", "role": "customer",
                "display": "A", "date": "2026-12-21", "region": "mo",
                "dup_suppressed": True, "items": [{"name": "12", "amount": 35,
                "includes": []}], "issues": [], "source_text": "12各35"}
        state["contacts"] = [contact]
        state["bills"] = [bill]
        report = bk.ledger_data_text(state, "2026-12-21")
        self.assertNotIn("第1笔", report)
        self.assertNotIn("12 计算", report)


class ImageRecognitionTest(unittest.TestCase):
    def _settings(self):
        return bk.normalize_settings({"api_key": "k"})

    def test_unreadable_image_not_promised_to_model(self):
        captured = {}
        def opener(request, timeout=None):
            import json as _json
            captured.update(_json.loads(request.data.decode()))
            class R:
                def read(self):
                    return _json.dumps({"choices": [{"message": {"content":
                        '{"items":[],"issues":[{"label":"图片","reason":'
                        '"图片内容未带可识别图像","source_message_id":"0:1:9"}]}'}}]}
                        ).encode()
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return R()
        msgs = [{"shard": 0, "local_id": 1, "server_id": 9, "kind": "image", "is_sender": True,
                 "time_str": "2026-12-21 10:00", "text": ""}]
        bills, info = bk.analyze_messages(
            "supplier", "S", msgs, self._settings(), {}, opener=opener,
            products=[])
        text = str(captured)
        self.assertIn("本机未能读取", text)
        self.assertEqual(bills, [])  # complaint issue dropped, no fake bill

    def test_model_unseen_image_flagged(self):
        def opener(request, timeout=None):
            import json as _json
            class R:
                def read(self):
                    return _json.dumps({"choices": [{"message": {"content":
                        '{"items":[],"issues":[{"label":"图片","reason":'
                        '"图片内容未带可识别图像","source_message_id":"0:1:9"}]}'}}]}
                        ).encode()
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return R()
        msgs = [{"shard": 0, "local_id": 1, "server_id": 9, "kind": "image", "is_sender": False,
                 "time_str": "2026-12-21 10:00", "text": ""}]
        bills, info = bk.analyze_messages(
            "customer", "C", msgs, self._settings(),
            {"0:1:9": "data:image/jpeg;base64,AAAA"}, opener=opener, products=[])
        # Completeness: never silently drop the image bill; it
        # becomes a visible 待核对 issue after the single retry.
        self.assertEqual(len(bills), 1)
        self.assertTrue(bills[0]["issues"])
        self.assertTrue(info["images_dropped"])


class ForwardReconciliationTest(unittest.TestCase):
    def bill(self, identity, role, text="original", owner="customer", at="10:00:00", **extra):
        return {"id": identity, "role": role, "contact_id": owner,
                "display": owner, "scope": "account", "date": "2026-12-20",
                "source_time": "2026-12-20 " + at, "source_text": text,
                "source_kind": "text", "region": "mo", "items": [], "issues": [], **extra}

    def test_pairing_keeps_each_side_own_recognition(self):
        # Separate recognition first, pairing after: pairing only marks
        # the relationship, each side counts at its own amount, and a
        # disagreement is flagged 待复查 instead of auto-overwritten.
        c = self.bill("c", "customer", items=[{"name": "01", "amount": 10}])
        s = self.bill("s", "supplier", at="11:00:00",
                      items=[{"name": "01", "amount": 99}])
        state = {"bills": [c, s]}
        result = bk.reconcile_supplier_bills(state)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["mismatch"], 1)
        self.assertEqual(s["items"], [{"name": "01", "amount": 99}])
        self.assertEqual(c["items"], [{"name": "01", "amount": 10}])
        self.assertEqual(s["paired_bill_id"], "c")
        self.assertEqual(c["paired_bill_id"], "s")
        self.assertEqual(s["pair_status"], "mismatch")
        self.assertTrue(s["recognition_mismatch"])
        self.assertIn("01", s["pair_difference"])
        self.assertEqual(bk.plain_bill_total(s), 99)
        # Correcting the customer side does not rewrite the supplier
        # bill; once they agree the review flag clears.
        c["items"][0]["amount"] = 99
        bk.reconcile_supplier_bills(state)
        self.assertEqual(s["items"][0]["amount"], 99)
        self.assertFalse(s["recognition_mismatch"])
        self.assertEqual(s["pair_status"], "paired")
        c["void"] = True
        self.assertEqual(bk.reconcile_supplier_bills(state)["unmatched"], 1)
        # Unmatched is only a reminder: the supplier bill still counts
        # at its own model-2 recognition, never zero.
        self.assertEqual(s["items"], [{"name": "01", "amount": 99}])
        self.assertEqual(bk.plain_bill_total(s), 99)

    def test_unmatched_supplier_counts_with_reminder_and_approval_no_double(self):
        state = bk.normalize_state(None)
        s = self.bill("s", "supplier", text="extra channel", owner="sup",
                      items=[{"name": "12", "amount": 70}], issues=[])
        state["bills"] = [s]
        result = bk.reconcile_supplier_bills(state)
        self.assertEqual(result["unmatched"], 1)
        self.assertEqual(s["match_status"], "unmatched")
        self.assertIn("未找到客户原单", s["match_reason"])
        self.assertEqual(bk.plain_bill_total(s), 70)
        summary = bk.ledger_summary(state["bills"], state["settings"],
                                    state["products"], "2026-12-20")
        self.assertEqual((summary["customer"], summary["supplier"],
                          summary["diff"]), (0, 70, -70))
        data = bk.excel_data(state, "2026-12-20")
        self.assertEqual(data["plain"]["supplier"], 70)
        self.assertEqual(data["final"]["supplier"], 70)
        detail = [d for d in data["detail_plain"] if d["role"] == "supplier"]
        self.assertEqual(detail[0]["total"], 70)
        self.assertIn("供应商无原单", detail[0]["status"])
        # 认可补差: opposite-side adjustment flattens the diff; the
        # supplier bill itself still counts once at its own amount.
        adjustment = self.bill("a", "customer", text="认可补差", owner="sup",
                               source_kind="adjustment",
                               items=[{"name": "12", "amount": 70}])
        s["difference_approved"] = True
        state["bills"].append(adjustment)
        bk.reconcile_supplier_bills(state)
        self.assertEqual(s["match_status"], "approved")
        self.assertEqual(bk.plain_bill_total(s), 70)
        summary = bk.ledger_summary(state["bills"], state["settings"],
                                    state["products"], "2026-12-20")
        self.assertEqual((summary["customer"], summary["supplier"],
                          summary["diff"]), (70, 70, 0))

    def test_repeated_originals_are_consumed_once_in_time_order(self):
        bills = [self.bill("c1", "customer"),
                 self.bill("c2", "customer", at="10:01:00"),
                 self.bill("s1", "supplier", at="11:00:00"),
                 self.bill("s2", "supplier", at="11:01:00"),
                 self.bill("s3", "supplier", at="11:02:00")]
        result = bk.reconcile_supplier_bills({"bills": bills})
        self.assertEqual((result["matched"], result["unmatched"]), (2, 1))
        self.assertEqual(bills[2]["matched_customer_bill_id"], "c1")
        self.assertEqual(bills[3]["matched_customer_bill_id"], "c2")

    def test_trailing_arithmetic_note_does_not_block_forward_match(self):
        original = ("12.24.36.41各15（30×15=450）")
        forwarded = "12.24.36.41各15"
        customer = self.bill("c", "customer", text=original)
        customer["items"] = [{"name": "12.24.36.41", "amount": 450}]
        supplier = self.bill("s", "supplier", text=forwarded, at="11:00:00")
        state = {"bills": [customer, supplier]}

        result = bk.reconcile_supplier_bills(state)

        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["customer_missing"], 0)
        self.assertEqual(supplier["matched_customer_bill_id"], "c")
        self.assertEqual(supplier["items"], customer["items"])

    def test_arithmetic_note_does_not_match_different_bet_text(self):
        customer = self.bill("c", "customer", text="12.24.36各15（30×15=450）")
        supplier = self.bill("s", "supplier", text="12.24.36各10", at="11:00:00")
        result = bk.reconcile_supplier_bills({"bills": [customer, supplier]})
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["customer_missing"], 1)

    def test_multiple_customers_require_confirmation(self):
        c1 = self.bill("c1", "customer", owner="one")
        c2 = self.bill("c2", "customer", owner="two")
        s = self.bill("s", "supplier", at="11:00:00")
        state = {"bills": [c1, c2, s]}
        self.assertEqual(bk.reconcile_supplier_bills(state)["ambiguous"], 1)
        s["manual_customer_bill_id"] = "c2"
        self.assertEqual(bk.reconcile_supplier_bills(state)["matched"], 1)
        self.assertEqual(s["matched_customer_bill_id"], "c2")
        self.assertEqual(c1["forward_status"], "missing")

    def test_image_placeholder_never_matches_and_main_hash_does(self):
        c = self.bill("c", "customer", source_kind="image", source_text="[图片]")
        s = self.bill("s", "supplier", source_kind="image", source_text="[图片]", at="11:00:00")
        state = {"bills": [c, s]}
        self.assertEqual(bk.reconcile_supplier_bills(state)["matched"], 0)
        c["source_media_hashes"], s["source_media_hashes"] = ["abc"], ["ABC"]
        self.assertEqual(bk.reconcile_supplier_bills(state)["matched"], 1)
        source = bk.message_source({"_media": {"hashes": ["thumb"], "thumbnail_hashes": ["thumb"]}})
        self.assertEqual(source["source_media_hashes"], [])

    def test_future_and_other_account_do_not_match(self):
        c = self.bill("c", "customer", at="12:00:00")
        other = self.bill("other", "customer", scope="other")
        s = self.bill("s", "supplier", at="11:00:00")
        result = bk.reconcile_supplier_bills({"bills": [c, other, s]})
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["customer_missing"], 2)

    def test_cross_midnight_forward_and_day_summary(self):
        c = self.bill("c", "customer", at="23:59:00")
        s = self.bill("s", "supplier", date="2026-12-21", source_time="2026-12-21 00:01:00")
        result = bk.reconcile_supplier_bills({"bills": [c, s]}, "2026-12-21")
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["customer_missing"], 0)

    def test_message_metadata_preserves_full_text(self):
        message = msg(1, "x" * 800)
        source = bk.message_source(message)
        self.assertEqual(len(source["source_text"]), 800)
        self.assertEqual(bk.supplier_forwards([message])[0]["items"], [])

    def test_rerecognition_preserves_bill_identity_and_manual_link(self):
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "supplier", "s", "supplier", "account")
        data = bk.supplier_forwards([msg(1, "text")])
        recorded, _ = bk.record_bills(state, contact, data)
        identity = recorded[0]["id"]
        recorded[0]["manual_customer_bill_id"] = "c"
        recorded, _ = bk.record_bills(state, contact, data)
        self.assertEqual(recorded[0]["id"], identity)
        self.assertEqual(recorded[0]["manual_customer_bill_id"], "c")

    def test_ai_shortlists_only_eligible_originals(self):
        forward = self.bill("s", "supplier", text="01，02各10", at="11:00:00")
        candidates = [
            self.bill("near", "customer", text="01 02各10（合计20）", forward_status="missing"),
            self.bill("used", "customer", forward_status="matched"),
            self.bill("late", "customer", at="12:00:00", forward_status="missing"),
            self.bill("other", "customer", scope="other", forward_status="missing"),
        ]
        self.assertEqual([b["id"] for b in bk.forward_ai_candidates(forward, candidates)], ["near"])

    def test_ai_suggestion_accepts_only_candidates_and_remains_unbooked(self):
        c = self.bill("c", "customer", text="01各10（合计10）")
        s = self.bill("s", "supplier", text="01各10", at="11:00:00")
        state = {"bills": [c, s]}
        settings = {**bk.normalize_settings(None), "api_key": "fixture"}
        def reply(identity):
            def opener(request, timeout):
                payload = {"choices": [{"message": {"content": json.dumps(
                    {"customer_bill_id": identity, "reason": "备注差异"})}}]}
                return FakeResponse(json.dumps(payload).encode())
            return opener
        bk.reconcile_supplier_bills(state)
        candidates = bk.forward_ai_candidates(s, [c])
        self.assertIsNone(bk.suggest_forward_match(settings, s, candidates, opener=reply("fake")))
        s["ai_match_suggestion"] = bk.suggest_forward_match(settings, s, candidates, opener=reply("c"))
        self.assertEqual(bk.reconcile_supplier_bills(state)["matched"], 0)
        self.assertEqual(s["ai_match_suggestion"]["display"], "customer")
        self.assertEqual(s["items"], [])
        s["manual_customer_bill_id"] = "c"
        self.assertEqual(bk.reconcile_supplier_bills(state)["matched"], 1)
        self.assertNotIn("ai_match_suggestion", s)

    def test_ai_suggestion_keeps_multifactor_checks_for_different_wording(self):
        c = self.bill("c", "customer", text="平特马各 20 元，共计 240 元")
        s = self.bill("s", "supplier", text="平马 20\n合计240", at="11:00:00")
        settings = {**bk.normalize_settings(None), "api_key": "fixture"}
        bk.reconcile_supplier_bills({"bills": [c, s]})

        def opener(request, timeout):
            body = json.loads(request.data.decode())
            prompt = body["messages"][0]["content"]
            self.assertIn("号码集合", prompt)
            self.assertIn("confidence", prompt)
            payload = {"choices": [{"message": {"content": json.dumps({
                "customer_bill_id": "c", "confidence": 0.98,
                "checks": {"numbers": "一致", "play": "简称等价",
                            "unit_amount": "一致", "total_amount": "一致",
                            "repetitions": "一致", "time": "合理"},
                "reason": "玩法简称等价，金额和重复数吻合"})}}]}
            return FakeResponse(json.dumps(payload).encode())

        suggestion = bk.suggest_forward_match(
            settings, s, bk.forward_ai_candidates(s, [c]), opener=opener)
        self.assertEqual(suggestion["customer_bill_id"], "c")
        self.assertEqual(suggestion["checks"]["play"], "简称等价")
        self.assertEqual(suggestion["confidence"], 0.98)



class RoleModelTest(unittest.TestCase):
    def _opener(self, replies):
        calls = []
        def opener(request, timeout=None):
            import json as _json
            body = _json.loads(request.data.decode())
            calls.append(body["model"])
            content = replies[body["model"]]
            class R:
                def read(self):
                    return _json.dumps({"choices": [{"message": {
                        "content": content}}]}).encode()
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return R()
        opener.calls = calls
        return opener

    def _settings(self):
        return bk.normalize_settings(
            {"api_key": "k1", "model": "m1", "model_2": "m2",
             "api_key_2": "k2"})

    def test_customer_model1_supplier_model2(self):
        reply = '{"items":[{"product":"12","amount":35,"region":"mo",' \
                '"source_message_id":"0:1:9"}],"issues":[]}'
        products = bk.normalize_state({})["products"]
        msgs = [{"shard": 0, "local_id": 1, "server_id": 9, "kind": "image",
                 "is_sender": False, "time_str": "2026-12-22 10:00",
                 "text": ""}]
        opener = self._opener({"m1": reply, "m2": reply})
        bills, info = bk.analyze_messages(
            "customer", "C", msgs, self._settings(),
            {"0:1:9": "data:image/jpeg;base64,AAAA"}, opener=opener,
            products=products)
        self.assertEqual(opener.calls, ["m1"])
        self.assertEqual(bills[0]["recognized_by"], 1)
        opener = self._opener({"m1": reply, "m2": reply})
        bills, info = bk.analyze_messages(
            "supplier", "S", msgs, self._settings(),
            {"0:1:9": "data:image/jpeg;base64,AAAA"}, opener=opener,
            products=products)
        self.assertEqual(opener.calls, ["m2"])
        self.assertEqual(bills[0]["recognized_by"], 2)

    def test_same_image_mismatch_and_adjudication(self):
        customer = {"id": "c", "role": "customer", "contact_id": "c1",
                    "display": "C", "scope": "a", "date": "2026-12-22",
                    "source_time": "2026-12-22 10:00:00",
                    "source_kind": "image", "source_text": "",
                    "source_media_hashes": ["abc"], "region": "mo",
                    "items": [{"name": "12", "unit_price": 35, "amount": 35}],
                    "issues": []}
        supplier = {"id": "s", "role": "supplier", "contact_id": "s1",
                    "display": "S", "scope": "a", "date": "2026-12-22",
                    "source_time": "2026-12-22 11:00:00",
                    "source_kind": "image", "source_text": "",
                    "source_media_hashes": ["abc"], "region": "mo",
                    "recognized_by": 2,
                    "items": [{"name": "12", "unit_price": 30, "amount": 30}],
                    "issues": []}
        state = {"bills": [customer, supplier]}
        bk.reconcile_supplier_bills(state)
        self.assertTrue(supplier["recognition_mismatch"])
        pairs = bk.matched_mismatches(state)
        self.assertEqual(len(pairs), 1)
        opener = self._opener({"m1": '{"items":[{"product":"12","amount":35,'
            '"region":"mo","source_message_id":"adjudicate"}],"issues":[],'
            '"texts":[{"source_message_id":"adjudicate",'
            '"recognized_text":"门：12 35 合计35"}]}'})
        products = bk.normalize_state({})["products"]
        items, issues, region, recognized = bk.adjudicate_image_bill(
            self._settings(), "data:image/jpeg;base64,AAAA",
            customer["items"],
            supplier["previous_recognition"]["items"], products,
            opener=opener)
        self.assertEqual(items[0]["amount"], 35)
        self.assertEqual(recognized, "门：12 35 合计35")
        self.assertEqual(opener.calls, ["m1"])


class ApiServerTest(unittest.TestCase):
    def setUp(self):
        from core.api_server import ApiServer

        class FakeService:
            def call(self, action, payload):
                if action == "bookkeeping_state":
                    return {"settings": {}, "bills": []}
                raise ValueError("不支持的操作")

            def bookkeeping_excel_bytes(self, day=None):
                return b"PK-fake-xlsx", day or "2026-12-22"

            def bookkeeping_excel_data(self, payload):
                return {"date": payload.get("date") or "2026-12-22",
                        "plain": {"customer": 185, "supplier": 10,
                                  "diff": 175, "columns": []},
                        "final": {"customer": 185, "supplier": 10,
                                  "diff": 175, "columns": []},
                        "detail": []}

        self.server = ApiServer(FakeService(), 0, "test-token-123")
        self.server.start()
        self.base = f"http://127.0.0.1:{self.server.actual_port}"

    def tearDown(self):
        self.server.stop()

    def _request(self, path, body=None, token=None):
        import json as _json
        import urllib.error
        import urllib.request
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Moect-Token"] = token
        request = urllib.request.Request(
            self.base + path,
            data=_json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, _json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, _json.loads(error.read())

    def test_health_without_token(self):
        status, body = self._request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "app": "Moect"})

    def test_call_with_token(self):
        status, body = self._request(
            "/api/call", {"action": "bookkeeping_state", "payload": {}},
            token="test-token-123")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"], {"settings": {}, "bills": []})

    def test_call_without_token_rejected(self):
        status, body = self._request(
            "/api/call", {"action": "bookkeeping_state", "payload": {}})
        self.assertEqual(status, 401)
        self.assertEqual(body, {"ok": False, "error": "令牌不正确"})

    def test_non_whitelisted_action_rejected(self):
        for action in ("delete_task", "bookkeeping_clear_all",
                       "bookkeeping_export_html", "window_close"):
            status, body = self._request(
                "/api/call", {"action": action, "payload": {}},
                token="test-token-123")
            self.assertEqual(status, 403, action)
            self.assertFalse(body["ok"])

    def test_report_server_on_by_default(self):
        # Bundled with Moect: no config at all -> enabled, token made.
        settings = bk.normalize_settings(None, None)
        self.assertTrue(settings["api_server_enabled"])
        self.assertEqual(settings["api_server_port"], 8765)
        self.assertEqual(len(settings["api_server_token"]), 16)
        # An explicit off in an old config is respected.
        off = bk.normalize_settings(
            None, {"api_server_enabled": False, "api_server_token": "x"})
        self.assertFalse(off["api_server_enabled"])

    def test_settings_token_generated_and_kept(self):
        settings = bk.normalize_settings({"api_server_enabled": True})
        self.assertEqual(settings["api_server_port"], 8765)
        self.assertEqual(len(settings["api_server_token"]), 16)
        again = bk.normalize_settings(
            {"api_server_enabled": True, "api_server_token": ""}, settings)
        self.assertEqual(again["api_server_token"],
                         settings["api_server_token"])


class AdjustmentGroupingTest(unittest.TestCase):
    """认可补差: adjustment bill carries the original contact id but the
    opposite role; every grouping must count it on its own side."""

    def _state(self):
        return {"settings": bk.normalize_settings(None, None), "products": [],
                "contacts": [{"id": "s1", "role": "supplier",
                              "display": "供应商甲"}],
                "bills": [
                    {"id": "b1", "contact_id": "s1", "role": "supplier",
                     "display": "供应商甲", "date": "2026-12-22",
                     "region": "mo",
                     "items": [{"name": "马", "amount": 100}]},
                    {"id": "a1", "contact_id": "s1", "role": "customer",
                     "display": "补差（认可）", "date": "2026-12-22",
                     "region": "mo", "source_kind": "adjustment",
                     "items": [{"name": "马", "amount": 100}]},
                ]}

    def test_table_csv_flattens(self):
        csv_text = bk.render_table_csv(self._state(), "2026-12-22")
        self.assertIn("补差（认可）·供应商甲", csv_text)
        self.assertIn("客户总数,100,供应商总数,100,差值,0", csv_text)

    def test_ledger_data_text_flattens(self):
        text = bk.ledger_data_text(self._state(), "2026-12-22")
        self.assertIn("全部合计：客户 ¥100，供应商 ¥100，差值 ¥0", text)
        self.assertIn("客户 补差（认可）·供应商甲", text)


class RecognizedTextTest(unittest.TestCase):
    def test_image_recognized_text_recorded(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "ai",
                    "api_key": "test"}
        def opener(request, timeout):
            reply = {"choices": [{"message": {"content": json.dumps({
                "items": [{"product": "12", "amount": 10, "region": "mo",
                           "source_message_id": "0:7:7"}],
                "issues": [],
                "texts": [{"source_message_id": "0:7:7",
                           "recognized_text": "门：12. 8.\n10. 5. 合计15"}]})}}]}
            return FakeResponse(json.dumps(reply).encode())
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(7, "", kind="image")], settings,
            image_urls={"0:7:7": "data:image/jpeg;base64,x"},
            opener=opener, products=state["products"])
        self.assertEqual(datas[0]["recognized_text"],
                         "门：12. 8.\n10. 5. 合计15")

    def test_text_fallback_and_prompt_requires_texts(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "ai",
                    "api_key": "test"}
        opener = ai_opener([{"product": "1", "amount": 35, "region": "mo",
                             "source_message_id": "0:1:1"}])
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "1 35")], settings,
            opener=opener, products=state["products"])
        self.assertEqual(datas[0]["recognized_text"], "1 35")
        self.assertIn("recognized_text",
                      bk.build_prompt(settings, state["products"]))


class ExcelExportTest(unittest.TestCase):
    def _state(self):
        settings = bk.normalize_settings(None, None)
        # 马 is the Macau 特价 unique product with qty 2: plain detail
        # must ignore it, settlement detail adds +175 adjustment.
        settings["special_products"] = [
            {"product_id": "horse", "region": "mo", "kind": "special",
             "qty": 2}]
        return {"settings": settings,
                "products": [{"id": "horse", "name": "马"}],
                "contacts": [
                    {"id": "c1", "role": "customer", "display": "客户甲"},
                    {"id": "s1", "role": "supplier", "display": "供应商甲"}],
                "bills": [
                    {"id": "b1", "contact_id": "c1", "role": "customer",
                     "display": "客户甲", "date": "2026-12-22",
                     "region": "mo", "source_kind": "image",
                     "source_time": "2026-12-22 10:00:00",
                     "recognized_text": "门：马35 合计175",
                     "items": [{"name": "马", "product_id": "horse",
                                "unit_price": 35,
                                "count": 5, "amount": 175}],
                     "issues": []},
                    {"id": "b2", "contact_id": "s1", "role": "supplier",
                     "display": "供应商甲", "date": "2026-12-22",
                     "region": "mo", "source_kind": "text",
                     "source_time": "2026-12-22 11:00:00",
                     "source_text": "12 10",
                     "items": [{"name": "12", "unit_price": 10,
                                "count": 1, "amount": 10}],
                     "issues": []},
                    {"id": "a1", "contact_id": "s1", "role": "customer",
                     "display": "补差（认可）", "date": "2026-12-22",
                     "region": "mo", "source_kind": "adjustment",
                     "items": [{"name": "12", "amount": 10}],
                     "issues": []},
                ]}

    def test_excel_data_four_sheets_source(self):
        data = bk.excel_data(self._state(), "2026-12-22")
        self.assertEqual(data["plain"]["customer"], 185)
        self.assertEqual(data["plain"]["supplier"], 10)
        self.assertEqual(data["plain"]["diff"], 175)
        plain = {d["contact"]: d for d in data["detail_plain"]}
        final = {d["contact"]: d for d in data["detail_final"]}
        self.assertEqual(plain["客户甲"]["recognized_text"],
                         "门：马35 合计175")
        # 账明细: originals only, no 特价 adjustment line or amount.
        self.assertEqual(plain["客户甲"]["calc_text"], "马 35×5个=175")
        self.assertNotIn("独特调整", plain["客户甲"]["calc_text"])
        self.assertEqual(plain["客户甲"]["unique_adjustments"], [])
        self.assertEqual(plain["客户甲"]["unique_marks"],
                         [{"product": "马", "kind": "特价"}])
        self.assertEqual(plain["客户甲"]["total"], 175)
        # 结算明细: bill rows identical to 账明细; adjustments are
        # appended after, never interleaved into the bill.
        self.assertEqual(final["客户甲"]["calc_text"],
                         plain["客户甲"]["calc_text"])
        self.assertNotIn("独特调整", final["客户甲"]["calc_text"])
        self.assertEqual(
            [a["text"] for a in final["客户甲"]["unique_adjustments"]],
            ["独特调整（特价）：-175 + 175×2=350 → +175"])
        self.assertEqual(final["客户甲"]["adjustment_total"], 175)
        self.assertEqual(final["客户甲"]["total"], 350)
        self.assertEqual(
            sum(d["total"] for d in data["detail_final"])
            - sum(d["total"] for d in data["detail_plain"]),
            sum(d["adjustment_total"] for d in data["detail_final"]))
        self.assertEqual(plain["供应商甲"]["recognized_text"], "12 10")
        self.assertEqual(plain["供应商甲"]["calc_text"], "12号 10×1=10")
        # Matrix columns: customers left (adjustment column on the
        # customer side), suppliers right, amounts down the column.
        columns = data["plain"]["columns"]
        self.assertEqual(
            [(c["contact"], c["role"], c["amounts"], c["total"])
             for c in columns],
            [("客户甲", "customer", [175], 175),
             ("补差（认可）·供应商甲", "customer", [10], 10),
             ("供应商甲", "supplier", [10], 10)])
        # 结算账单 front identical to 总账单 cell for cell; purple
        # 特价/平价 adjustments appended after; settlement total in
        # the header total row, not repeated at the bottom.
        final_columns = data["final"]["columns"]
        self.assertEqual(
            [(c["contact"], c["amounts"], c["total"])
             for c in final_columns],
            [(c["contact"], c["amounts"], c["total"]) for c in columns])
        horse = final_columns[0]
        self.assertEqual(
            [(a["product"], a["kind"], a["delta"])
             for a in horse["adjustments"]],
            [("马", "特价", 175)])
        self.assertEqual(horse["adjustment_total"], 175)
        self.assertEqual(horse["settlement_total"],
                         horse["total"] + horse["adjustment_total"])
        self.assertEqual(data["final"]["plain_customer"], 185)
        self.assertEqual(data["final"]["adjustment_customer"], 175)
        self.assertEqual(data["final"]["customer"], 185 + 175)

    def test_render_excel_workbook(self):
        import importlib.util
        if importlib.util.find_spec("xlsxwriter") is None:
            self.skipTest("xlsxwriter not installed in this environment")
        import io
        import zipfile
        raw = bk.render_excel(self._state(), "2026-12-22")
        self.assertTrue(raw.startswith(b"PK"))
        archive = zipfile.ZipFile(io.BytesIO(raw))
        workbook = archive.read("xl/workbook.xml").decode()
        for sheet in ("总账单", "结算账单", "账明细", "结算明细"):
            self.assertIn(sheet, workbook)
        shared = archive.read("xl/sharedStrings.xml").decode()
        self.assertIn("门：马35 合计175", shared)
        self.assertIn("马 35×5个=175", shared)
        self.assertIn("独特调整（特价）：-175 + 175×2=350 → +175", shared)
        self.assertIn("补差（认可）·供应商甲", shared)
        # Settlement total in the header total row: role row notes
        # 普通 -> 调整, and no bottom 结算总数 separator row remains.
        self.assertIn("客户 · 普通175+175", shared)
        self.assertNotIn(">结算总数<", shared)
        self.assertIn("客户结算总数", shared)

    def test_render_report_html_offline_same_layout(self):
        # Exported HTML = core/mobile.html verbatim; the only diff is
        # one injected script embedding the data + auto-unlock flag.
        import re
        from pathlib import Path
        state = self._state()
        # Bill text must not break out of the embedded script.
        state["bills"][0]["recognized_text"] = "门：马35 </script>合计175"
        page = bk.render_report_html(state, "2026-12-22")
        for tab in ("总账单", "结算账单", "账明细", "结算明细"):
            self.assertIn(tab, page)
        template = (Path(__file__).parent.parent / "core" / "mobile.html"
                    ).read_text(encoding="utf-8")
        match = re.search(
            r"<script>window\.__REPORT_DATA__=(.*?);"
            r"window\.__REPORT_AUTO_UNLOCK__=true;</script>\n",
            page, re.S)
        self.assertIsNotNone(match)
        # Removing the injection reproduces the template byte for byte:
        # same HTML/CSS/JS, lock screen included, nothing restyled.
        self.assertEqual(page[:match.start()] + page[match.end():],
                         template)
        # Embedded amounts identical to excel_data.
        embedded = json.loads(match.group(1).replace("<\\/", "</"))
        expected = bk.excel_data(state, "2026-12-22")
        self.assertEqual(embedded, expected)
        self.assertEqual(embedded["plain"]["customer"], 185)
        self.assertEqual(embedded["final"]["customer"], 185 + 175)
        # Page JS prefers embedded data, so opening the file offline
        # never fetches /api/report.
        self.assertIn("if(window.__REPORT_DATA__){", page)
        self.assertLess(page.index("window.__REPORT_DATA__"),
                        page.index("fetch('/api/report')"))

class MobileAndExportApiTest(ApiServerTest):
    def _raw(self, path, token=None):
        import urllib.error
        import urllib.request
        headers = {"X-Moect-Token": token} if token else {}
        request = urllib.request.Request(self.base + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def test_mobile_page(self):
        status, headers, body = self._raw("/m")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        text = body.decode()
        for marker in ("总账单", "结算账单", "账明细", "结算明细",
                       "detail_plain", "detail_final", "/api/report"):
            self.assertIn(marker, text)
        # Read-only page: no download, no settings, no token entry.
        for banned in ("下载 Excel", "export.xlsx", "⚙️", "令牌",
                       "修改密码", "服务器地址"):
            self.assertNotIn(banned, text)
        # Settlement total in the header total row, never at bottom.
        self.assertIn("ctotal settle", text)
        self.assertNotIn("settle-total", text)

    def test_report_without_token_read_only(self):
        status, body = self._request("/api/report?date=2026-12-22")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["date"], "2026-12-22")
        self.assertEqual(body["result"]["plain"]["diff"], 175)
        # Writes still need the token.
        status, body = self._request(
            "/api/call",
            {"action": "bookkeeping_save_settings", "payload": {}})
        self.assertEqual(status, 401)

    def test_export_xlsx_token_header_and_query(self):
        status, headers, body = self._raw(
            "/api/export.xlsx?date=2026-12-22", token="test-token-123")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"PK-fake-xlsx")
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        status, _headers, body = self._raw(
            "/api/export.xlsx?token=test-token-123")
        self.assertEqual(status, 200)
        status, _headers, _body = self._raw("/api/export.xlsx")
        self.assertEqual(status, 401)


class ClearAndScheduleTest(unittest.TestCase):
    """清理保留会话删聊天+账；21:30 解析 / 03:00 清理定时。"""

    def _state_with_contact_and_bill(self):
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "customer", "wxid_a", "客户甲", "scope1")
        bk.add_contact(state, "supplier", "wxid_b", "供应商甲", "scope1")
        state["bills"].append({"id": "b1", "role": "customer",
                                "contact_id": contact["id"], "items": []})
        state["learning_examples"] = [{"source_text": "马35",
                                       "items": [{"product": "马",
                                                  "unit_price": 35}]}]
        return state, contact

    def test_clear_keeps_contacts_products_settings(self):
        state, contact = self._state_with_contact_and_bill()
        products_before = len(state["products"])
        removed = bk.clear_all(state, now=1_800_000_000)
        self.assertEqual(removed["bills"], 1)
        self.assertEqual(removed["contacts_kept"], 2)
        self.assertEqual([c["display"] for c in state["contacts"]],
                         ["客户甲", "供应商甲"])
        self.assertEqual(state["bills"], [])
        self.assertEqual(state["learning_examples"], [])
        self.assertEqual(len(state["products"]), products_before)
        self.assertEqual(state["cleared_at"], 1_800_000_000)
        self.assertEqual(contact["last_analyzed_at"], 0)
        # Watermark + schedule survive a config round-trip.
        again = bk.normalize_state(state)
        self.assertEqual(again["cleared_at"], 1_800_000_000)
        self.assertEqual(len(again["contacts"]), 2)

    def test_messages_after_clear_watermark(self):
        messages = [{"create_time": 100}, {"create_time": 200},
                    {"create_time": 300}, {"create_time": 0}]
        kept = bk.messages_after_clear(messages, 200)
        self.assertEqual([m["create_time"] for m in kept], [300])
        self.assertEqual(len(bk.messages_after_clear(messages, 0)), 4)

    def test_manual_clear_then_reconnect_restores_messages(self):
        # Bug: manual clear -> reconnect -> customer/supplier sessions
        # showed no messages because the watermark filtered forever.
        state, _ = self._state_with_contact_and_bill()
        bk.clear_all(state, now=1_800_000_000, manual=True)
        messages = [{"create_time": 1_799_999_000},
                    {"create_time": 1_800_000_500}]
        # Before reconnecting, recognition still only sees new messages
        # and the cleared bills do not come back on their own.
        self.assertEqual(
            len(bk.messages_after_clear(messages, state["cleared_at"])), 1)
        self.assertEqual(state["bills"], [])
        # A scheduled sync must not lift a manual clear.
        self.assertFalse(bk.note_reconnect(state, manual=False))
        self.assertEqual(state["cleared_at"], 1_800_000_000)
        # The user's own reconnect lifts it: all messages billable again.
        self.assertTrue(bk.note_reconnect(state, manual=True))
        self.assertEqual(state["cleared_at"], 0)
        self.assertEqual(
            len(bk.messages_after_clear(messages, state["cleared_at"])), 2)
        self.assertEqual(len(state["contacts"]), 2)

    def test_auto_clear_watermark_survives_reconnect_for_parse(self):
        # 03:00 automatic clear: the 21:30 parse must bill only that
        # day's new messages, so no reconnect (manual or scheduled)
        # lifts the watermark.
        state, _ = self._state_with_contact_and_bill()
        bk.clear_all(state, now=1_800_000_000, manual=False)
        self.assertFalse(bk.note_reconnect(state, manual=True))
        self.assertFalse(bk.note_reconnect(state, manual=False))
        messages = [{"create_time": 1_799_999_000},   # before 03:00 clear
                    {"create_time": 1_800_010_000}]   # that day, new
        kept = bk.messages_after_clear(messages, state["cleared_at"])
        self.assertEqual([m["create_time"] for m in kept], [1_800_010_000])
        # Flag survives a config round-trip.
        again = bk.normalize_state(state)
        self.assertFalse(again["clear_manual"])
        self.assertEqual(again["cleared_at"], 1_800_000_000)

    def test_legacy_cleared_state_reconnect_lifts_watermark(self):
        # States saved before clear_manual existed carry a manual
        # clear's watermark; reconnecting must fix the empty sessions.
        state = bk.normalize_state({"cleared_at": 1_800_000_000})
        self.assertTrue(state["clear_manual"])
        self.assertTrue(bk.note_reconnect(state, manual=True))
        self.assertEqual(state["cleared_at"], 0)

    def test_session_display_not_filtered_by_watermark(self):
        # Ordinary sessions showed messages while customer/supplier
        # sessions were empty: display must not apply the watermark.
        from pathlib import Path
        source = Path("core/service.py").read_text(encoding="utf-8")
        start = source.index("    def messages(self, payload):")
        end = source.index("    def qce_preview", start)
        self.assertNotIn("cleared_at", source[start:end])

    def test_clear_deletes_local_chat_storage(self):
        import tempfile
        from pathlib import Path
        from core import storage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            snapshot = root / "archives" / "acct" / "snapshot_1"
            snapshot.mkdir(parents=True)
            (snapshot / "message_0.db").write_bytes(b"chat-db")
            (snapshot / "session.db").write_bytes(b"session-db")
            (root / "media-cache").mkdir()
            (root / "media-cache" / "img.dat").write_bytes(b"img")
            (root / "previews").mkdir()
            (root / "previews" / "p.jpg").write_bytes(b"p")
            (root / "avatar-cache").mkdir()
            (root / "avatar-cache" / "a.jpg").write_bytes(b"a")

            class FakeService:
                storage_root = root
                config = {"storage_history": [], "storage_id": "x"}

                def __init__(self):
                    self.root = root

            removed = storage.clear_chat_data(FakeService())
            self.assertEqual(removed["files"], 4)
            self.assertFalse((root / "archives").exists())
            self.assertFalse((root / "media-cache").exists())
            self.assertFalse((root / "previews").exists())
            # Avatar cache is not chat data and stays.
            self.assertTrue((root / "avatar-cache" / "a.jpg").exists())
            # Second clear is a no-op, not an error.
            self.assertEqual(storage.clear_chat_data(FakeService())["files"], 0)

    def test_schedule_defaults_on_and_toggles_respected(self):
        settings = bk.normalize_settings(None, None)
        self.assertTrue(settings["auto_parse_enabled"])
        self.assertTrue(settings["auto_clear_enabled"])
        off = bk.normalize_settings({"auto_parse_enabled": False}, settings)
        self.assertFalse(off["auto_parse_enabled"])
        self.assertTrue(off["auto_clear_enabled"])

    def test_due_jobs_windows_and_no_catchup(self):
        from datetime import datetime
        from core import scheduler
        empty = scheduler.normalize_schedule(None)
        at = lambda h, m=0: datetime(2026, 12, 22, h, m)
        self.assertEqual(scheduler.due_jobs(at(21, 29), empty), [])
        self.assertEqual(scheduler.due_jobs(at(21, 30), empty), ["parse"])
        self.assertEqual(scheduler.due_jobs(at(23, 59), empty), ["parse"])
        self.assertEqual(scheduler.due_jobs(at(2, 59), empty), [])
        self.assertEqual(scheduler.due_jobs(at(3, 0), empty), ["clear"])
        self.assertEqual(scheduler.due_jobs(at(5, 59), empty), ["clear"])
        # Missed windows are not caught up later in the day.
        self.assertEqual(scheduler.due_jobs(at(10, 0), empty), [])
        self.assertEqual(scheduler.due_jobs(at(18, 0), empty), [])
        # Already ran today -> not again, even after a restart.
        ran = {**empty, "last_auto_parse_date": "2026-12-22",
               "last_auto_clear_date": "2026-12-22"}
        self.assertEqual(scheduler.due_jobs(at(21, 45), ran), [])
        self.assertEqual(scheduler.due_jobs(at(3, 30), ran), [])
        # Toggles off -> never due.
        self.assertEqual(scheduler.due_jobs(
            at(21, 30), empty, parse_enabled=False), [])
        self.assertEqual(scheduler.due_jobs(
            at(3, 30), empty, clear_enabled=False), [])

    def test_run_due_jobs_records_and_clear_retries(self):
        from datetime import datetime
        from core import scheduler
        state = {"settings": {"auto_parse_enabled": True,
                              "auto_clear_enabled": True},
                 "schedule": scheduler.normalize_schedule(None)}
        calls = []
        jobs = scheduler.run_due_jobs(
            state, datetime(2026, 12, 22, 21, 30),
            lambda: calls.append("parse") or "解析 2/2 个会话，新增 3 笔账",
            lambda: calls.append("clear"))
        self.assertEqual(jobs, ["parse"])
        self.assertEqual(calls, ["parse"])
        self.assertEqual(state["schedule"]["last_auto_parse_date"],
                         "2026-12-22")
        self.assertIn("新增 3 笔账",
                      state["schedule"]["last_auto_parse_result"])
        # Same evening again: no second parse.
        self.assertEqual(scheduler.run_due_jobs(
            state, datetime(2026, 12, 22, 22, 0),
            lambda: calls.append("parse2"), lambda: None), [])
        self.assertEqual(calls, ["parse"])
        # Clear failure leaves the date unclaimed so the next tick retries.
        def boom():
            raise ValueError("任务进行中")
        scheduler.run_due_jobs(state, datetime(2026, 12, 23, 3, 0),
                               lambda: None, boom)
        self.assertEqual(state["schedule"]["last_auto_clear_date"], "")
        self.assertIn("失败", state["schedule"]["last_auto_clear_result"])
        jobs = scheduler.run_due_jobs(
            state, datetime(2026, 12, 23, 3, 5),
            lambda: None, lambda: "已清聊天记录和账单 5 笔")
        self.assertEqual(jobs, ["clear"])
        self.assertEqual(state["schedule"]["last_auto_clear_date"],
                         "2026-12-23")

    def test_manual_parse_all_syncs_then_summarizes(self):
        from core import scheduler
        calls = []

        class FakeService:
            def sync_sessions(self, manual=True):
                calls.append("sync")

            def bookkeeping_analyze_all(self, payload):
                calls.append(("analyze", payload))
                return {"results": [
                    {"display": "客户甲", "found": 4, "bills_recorded": 2},
                    {"display": "供应商甲", "error": "模型超时"}],
                    "bills": []}

        result = scheduler.run_parse_all(FakeService())
        self.assertEqual(calls, ["sync", ("analyze", {"full": False})])
        self.assertEqual(result["sessions"], 2)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["failures"], ["供应商甲"])
        self.assertEqual(result["bills_recorded"], 2)
        self.assertEqual(result["sync_error"], "")

        class SyncFails(FakeService):
            def sync_sessions(self, manual=True):
                raise ValueError("请先打开并登录电脑微信。")

        result = scheduler.run_parse_all(SyncFails())
        self.assertIn("微信", result["sync_error"])
        self.assertEqual(result["succeeded"], 1)  # still parsed snapshot

    def test_parse_and_clear_denied_over_api(self):
        from core.api_server import action_allowed
        self.assertFalse(action_allowed("bookkeeping_clear_all"))
        self.assertFalse(action_allowed("bookkeeping_parse_all"))
        self.assertTrue(action_allowed("bookkeeping_analyze_all"))
        self.assertFalse(action_allowed("bookkeeping_save_settings"))

    def test_mobile_pin_stored_as_hash_only_when_user_sets_it(self):
        import hashlib
        state = bk.normalize_state(None)
        self.assertEqual(state["settings"]["mobile_pin_hash"], "")
        self.assertFalse(bk.public_settings(state["settings"])
                         ["mobile_pin_set"])
        settings = bk.normalize_settings({"mobile_pin": "123456"},
                                         state["settings"])
        self.assertEqual(settings["mobile_pin_hash"],
                         hashlib.sha256(b"123456").hexdigest())
        public = bk.public_settings(settings)
        self.assertTrue(public["mobile_pin_set"])
        self.assertNotIn("mobile_pin_hash", public)
        # Saving other settings keeps the PIN; clearing removes it.
        kept = bk.normalize_settings({}, settings)
        self.assertEqual(kept["mobile_pin_hash"],
                         settings["mobile_pin_hash"])
        cleared = bk.normalize_settings({"clear_mobile_pin": True},
                                        settings)
        self.assertEqual(cleared["mobile_pin_hash"], "")


class MobileLockRedirectTest(unittest.TestCase):
    def test_wrong_pin_redirects_to_random_baidu(self):
        from pathlib import Path
        html = (Path(__file__).parent.parent / "core" / "mobile.html") \
            .read_text(encoding="utf-8")
        self.assertIn("location.replace(baidu[Math.floor("
                      "Math.random()*baidu.length)])", html)
        for url in ("https://www.baidu.com/", "https://news.baidu.com/",
                    "https://map.baidu.com/", "https://tieba.baidu.com/",
                    "https://zhidao.baidu.com/", "https://pan.baidu.com/"):
            self.assertIn(url, html)
        # No hint left behind; no PIN is built into the page -- the
        # hash is injected from the user's own local settings.
        self.assertNotIn("密码不正确", html)
        self.assertIn("hash(pin)===PIN_HASH", html)
        self.assertIn("window.__REPORT_PIN_HASH__", html)
        self.assertNotRegex(html, r"PIN_HASH='[0-9a-f]{64}'")
        self.assertIn("unlock()", html)


class MobileReportUiSpecTest(unittest.TestCase):
    """Report page rebuilt to the approved example UI, verbatim spec."""

    def html(self):
        from pathlib import Path
        return (Path(__file__).parent.parent / "core" / "mobile.html") \
            .read_text(encoding="utf-8")

    def test_example_ui_spec_markers(self):
        html = self.html()
        for marker in (
                "-apple-system,BlinkMacSystemFont,'PingFang SC'",
                "background:#e9e6f2", "max-width:480px", "height:100dvh",
                "height:min(932px,100dvh)", "border-radius:28px",
                "0 24px 70px rgba(50,40,110,.35)",
                "#6a5acd", "#5b21b6", "#1d4ed8", "#ece8f7", "#fbf9fe",
                "#f4f1fa", "#efeaff", "#f3efff", "#eaf1fe", "#faf9fd",
                "#cfcfcf", "#15803d", "#e6f7ee", "#b26a00", "#fdf0dd",
                "border-radius:999px", "min-height:38px",
                "width:118px", "width:126px", "font-size:17.5px",
                "height:52px", "top:52px", "height:54px",
                "border-top:2px solid #c9c2e6",
                "width:132px", "height:40px", "border:1px solid #e6e1f2",
                "width:54%", "width:46%", "height:48px", "top:48px",
                "height:34px", "font-size:16.5px", "adj-row",
                "background:#f7f5fb", "border-radius:18px",
                "max-width:320px", "height:64px", "border-radius:50%",
                "htmlCache", "scrollCache", "peopleCache",
                "personSelect", "· ${p.bills.length} 笔",
                "ctotal settle"):
            self.assertIn(marker, html)
        # No download/settings/sample-password hint on the real page.
        for banned in ("下载", "⚙", "014912", "settle-total"):
            self.assertNotIn(banned, html)

    def test_excel_data_computes_adjustments_once_per_bill(self):
        state = bk.normalize_state(None)
        state["settings"] = bk.normalize_settings(
            {"special_products": [{"product_id": "p25", "region": "mo",
                                   "kind": "special", "qty": -2}]})
        state["products"] = [{"id": "p25", "name": "25", "kind": "single",
                              "includes": []}]
        state["bills"] = [{
            "id": "b1", "role": "customer", "contact_id": "c1",
            "display": "甲", "date": "2026-12-22",
            "source_time": "2026-12-22 10:00:00", "region": "mo",
            "items": [{"name": "25", "product_id": "p25", "amount": 35,
                       "unit_price": 35, "count": 1}], "issues": []}]
        calls = []
        original = bk.unique_adjustments
        bk.unique_adjustments = lambda *a: (calls.append(1),
                                            original(*a))[1]
        try:
            data = bk.excel_data(state, "2026-12-22")
        finally:
            bk.unique_adjustments = original
        self.assertEqual(len(calls), 1)
        self.assertEqual(data["final"]["customer"], -70)
        self.assertEqual(
            data["detail_final"][0]["unique_adjustments"][0]["delta"],
            -105)

    def test_progress_action_not_on_lan(self):
        from core.api_server import action_allowed
        self.assertFalse(action_allowed("bookkeeping_progress"))


class AiPairingTest(unittest.TestCase):
    """Separate recognition, then AI pairing; disagreement = 待复查."""

    def bill(self, identity, role, text, at="10:00:00", **extra):
        return {"id": identity, "role": role, "contact_id": identity,
                "display": identity, "scope": "account",
                "date": "2026-12-22", "source_time": "2026-12-22 " + at,
                "source_text": text, "source_kind": "text",
                "region": "mo", "items": [], "issues": [], **extra}

    def settings(self):
        return {**bk.normalize_settings(None), "api_key": "fixture"}

    def opener(self, content):
        def open_(request, timeout=None):
            body = json.loads(request.data.decode())
            self.last_prompt = body["messages"][0]["content"]
            self.last_payload = json.loads(body["messages"][1]["content"])
            reply = {"choices": [{"message": {"content": content}}]}
            return FakeResponse(json.dumps(reply).encode())
        return open_

    def test_same_image_consistent_pair(self):
        c = self.bill("c", "customer", "", source_kind="image",
                      source_media_hashes=["abc"],
                      items=[{"name": "12", "amount": 35}])
        s = self.bill("s", "supplier", "", at="11:00:00",
                      source_kind="image", source_media_hashes=["ABC"],
                      recognized_by=2,
                      items=[{"name": "12", "amount": 35}])
        state = {"bills": [c, s]}
        result = bk.reconcile_supplier_bills(state)
        self.assertEqual((result["matched"], result["mismatch"]), (1, 0))
        self.assertEqual(s["pair_status"], "paired")
        self.assertEqual(bk.plain_bill_total(s), 35)

    def test_same_text_mismatch_flagged_not_auto_changed(self):
        c = self.bill("c", "customer", "12号35",
                      items=[{"name": "12", "amount": 35}])
        s = self.bill("s", "supplier", "12号35", at="11:00:00",
                      recognized_by=2,
                      items=[{"name": "12", "amount": 30}])
        state = {"bills": [c, s]}
        bk.reconcile_supplier_bills(state)
        self.assertTrue(s["recognition_mismatch"])
        self.assertEqual(s["pair_status"], "mismatch")
        # Neither side is overwritten; both count at their own amount.
        self.assertEqual(bk.plain_bill_total(c), 35)
        self.assertEqual(bk.plain_bill_total(s), 30)
        self.assertEqual(len(bk.matched_mismatches(state)), 1)

    def test_ai_pairing_pairs_rest_and_marks_difference(self):
        # Different wording, so local exact pairing cannot match them;
        # AI pairing does, and the amount difference stays 待复查.
        c = self.bill("c", "customer", "平特马各20",
                      items=[{"name": "马", "amount": 20}])
        s = self.bill("s", "supplier", "平马 20元", at="11:00:00",
                      recognized_by=2,
                      items=[{"name": "马", "amount": 25}])
        orphan = self.bill("s2", "supplier", "别的账", at="12:00:00",
                           recognized_by=2,
                           items=[{"name": "12", "amount": 70}])
        state = {"bills": [c, s, orphan]}
        bk.reconcile_supplier_bills(state)
        self.assertEqual(s["match_status"], "unmatched")
        content = json.dumps({"pairs": [{
            "customer_bill_id": "c", "supplier_bill_id": "s",
            "consistent": False,
            "difference": "马金额不同（客户20 / 供应商25）"},
            {"customer_bill_id": "fake", "supplier_bill_id": "s2",
             "consistent": True, "difference": ""}]})
        pairs = bk.ai_pair_bills(self.settings(), [c], [s, orphan],
                                 opener=self.opener(content))
        self.assertEqual(len(pairs), 1)  # fake id rejected
        self.assertIn("media_hashes",
                      self.last_payload["customers"][0])
        applied = bk.apply_ai_pairing(state, pairs)
        self.assertEqual(applied, 1)
        self.assertEqual(s["matched_customer_bill_id"], "c")
        self.assertEqual(s["paired_bill_id"], "c")
        self.assertTrue(s["recognition_mismatch"])
        self.assertIn("马金额不同", s["pair_difference"])
        self.assertEqual(bk.plain_bill_total(s), 25)
        # Unpaired supplier bill: reminder only, still counts.
        self.assertEqual(orphan["match_status"], "unmatched")
        self.assertEqual(bk.plain_bill_total(orphan), 70)

    def test_ai_pairing_failure_keeps_bills(self):
        c = self.bill("c", "customer", "12号35",
                      items=[{"name": "12", "amount": 35}])
        s = self.bill("s", "supplier", "转发12", at="11:00:00",
                      recognized_by=2,
                      items=[{"name": "12", "amount": 35}])
        state = {"bills": [c, s]}
        bk.reconcile_supplier_bills(state)

        def boom(request, timeout=None):
            raise OSError("network down")

        with self.assertRaises(ValueError):
            bk.ai_pair_bills(self.settings(), [c], [s], opener=boom)
        # Recognised bills untouched and still counted.
        self.assertEqual(bk.plain_bill_total(c), 35)
        self.assertEqual(bk.plain_bill_total(s), 35)
        self.assertEqual(s["match_status"], "unmatched")


class AiReviewTest(unittest.TestCase):
    """Inconsistent pair -> automatic AI review settles both sides."""

    def setUp(self):
        self.state = bk.normalize_state(None)
        self.products = self.state["products"]
        self.settings = {**self.state["settings"], "api_key": "k1",
                         "model": "m1", "model_2": "m2", "api_key_2": "k2"}
        self.customer = {
            "id": "c", "role": "customer", "contact_id": "c1",
            "display": "C", "scope": "a", "date": "2026-12-22",
            "source_time": "2026-12-22 10:00:00", "source_kind": "text",
            "source_text": "12号35", "region": "mo",
            "items": [{"name": "12", "amount": 35}], "issues": []}
        self.supplier = {
            "id": "s", "role": "supplier", "contact_id": "s1",
            "display": "S", "scope": "a", "date": "2026-12-22",
            "source_time": "2026-12-22 11:00:00", "source_kind": "text",
            "source_text": "12号35", "region": "mo", "recognized_by": 2,
            "items": [{"name": "12", "amount": 30}], "issues": []}
        self.state["bills"] = [self.customer, self.supplier]
        bk.reconcile_supplier_bills(self.state)
        assert self.supplier["recognition_mismatch"]

    def opener(self, replies):
        calls = []

        def open_(request, timeout=None):
            body = json.loads(request.data.decode())
            calls.append(body["model"])
            content = replies[body["model"]]
            if isinstance(content, Exception):
                raise content
            reply = {"choices": [{"message": {"content": content}}]}
            return FakeResponse(json.dumps(reply).encode())
        open_.calls = calls
        return open_

    def reply(self, amount):
        return json.dumps({
            "items": [{"product": "12", "amount": amount, "region": "mo",
                       "source_message_id": "adjudicate"}],
            "issues": [],
            "texts": [{"source_message_id": "adjudicate",
                       "recognized_text": "12号35"}]})

    def test_both_models_review_agree_settles_both_sides(self):
        opener = self.opener({"m1": self.reply(35), "m2": self.reply(35)})
        verdict = bk.ai_review_pair(
            self.settings, self.customer, self.supplier, self.products,
            opener=opener)
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertTrue(verdict["agreed"])
        bk.apply_ai_review(self.state, self.customer, self.supplier,
                           verdict)
        self.assertEqual(bk.plain_bill_total(self.customer), 35)
        self.assertEqual(bk.plain_bill_total(self.supplier), 35)
        self.assertFalse(self.supplier["recognition_mismatch"])
        self.assertTrue(self.supplier["ai_reviewed"])
        self.assertIn("AI已复查修正", self.supplier["review_note"])
        self.assertIn("12", self.supplier["review_note"])

    def test_review_disagreement_third_review_majority(self):
        replies = {"m1": self.reply(35), "m2": self.reply(30)}
        opener = self.opener(replies)
        verdict = bk.ai_review_pair(
            self.settings, self.customer, self.supplier, self.products,
            opener=opener)
        self.assertEqual(opener.calls, ["m1", "m2", "m1"])
        self.assertTrue(verdict["agreed"])
        bk.apply_ai_review(self.state, self.customer, self.supplier,
                           verdict)
        self.assertEqual(bk.plain_bill_total(self.supplier), 35)

    def test_review_failure_keeps_original_bills(self):
        opener = self.opener({"m1": OSError("down"),
                              "m2": OSError("down")})
        with self.assertRaises(ValueError):
            bk.ai_review_pair(
                self.settings, self.customer, self.supplier,
                self.products, opener=opener)
        self.assertEqual(bk.plain_bill_total(self.customer), 35)
        self.assertEqual(bk.plain_bill_total(self.supplier), 30)
        self.assertTrue(self.supplier["recognition_mismatch"])

    def test_consistent_pair_needs_no_review(self):
        self.supplier["items"] = [{"name": "12", "amount": 35}]
        self.supplier["previous_recognition"]["items"] = [
            {"name": "12", "amount": 35}]
        bk.reconcile_supplier_bills(self.state)
        self.assertFalse(self.supplier["recognition_mismatch"])
        self.assertEqual(bk.matched_mismatches(self.state), [])


class BatchedRecognitionTest(unittest.TestCase):
    """Big supplier sessions: split, concurrent, retry, incremental."""

    def _settings(self):
        state = bk.normalize_state(None)
        return state, {**state["settings"], "analysis_mode": "ai",
                       "api_key": "test", "api_key_2": "test2",
                       "model_2": "m2"}

    def _echo_opener(self, fail_marker=None, fail_times=0):
        """Reply with one item per message id seen in the request."""
        import re as _re
        calls = []
        state = {"fails": 0}

        def opener(request, timeout=None):
            body = json.dumps(json.loads(request.data), ensure_ascii=False)
            calls.append(body)
            if fail_marker and fail_marker in body \
                    and state["fails"] < fail_times:
                state["fails"] += 1
                raise OSError("模型超时")
            ids = sorted(set(_re.findall(r"\[(\d+:\d+:\d+)\]", body)),
                         key=lambda x: int(x.split(":")[1]))
            items = [{"product": "1", "amount": 10, "region": "mo",
                      "source_message_id": mid} for mid in ids]
            reply = {"choices": [{"message": {"content": json.dumps(
                {"items": items, "issues": []})}}]}
            return FakeResponse(json.dumps(reply).encode())
        opener.calls = calls
        return opener

    def test_big_session_splits_merges_and_dedupes(self):
        state, settings = self._settings()
        msgs = [msg(i, f"1号10 第{i}条") for i in range(1, 96)]
        opener = self._echo_opener()
        progress = []
        datas, info = bk.analyze_messages(
            "supplier", "供应商甲", msgs, settings, opener=opener,
            products=state["products"], progress=progress.append)
        self.assertGreaterEqual(info["batches"], 3)
        self.assertEqual(info["failed_batches"], [])
        self.assertEqual(len(opener.calls), info["batches"])
        mids = [d["source_message_ids"][0] for d in datas]
        self.assertEqual(len(mids), 95)
        self.assertEqual(len(set(mids)), 95)
        self.assertEqual(progress[-1]["done"], info["batches"])
        self.assertEqual(progress[-1]["total"], info["batches"])

    def test_small_session_not_split(self):
        state, settings = self._settings()
        msgs = [msg(i, "1号10") for i in range(1, 9)]
        opener = self._echo_opener()
        datas, info = bk.analyze_messages(
            "customer", "客户甲", msgs, settings, opener=opener,
            products=state["products"])
        self.assertEqual(info["batches"], 1)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(len(datas), 8)

    def test_many_images_split_by_image_cap(self):
        state, settings = self._settings()
        msgs = [msg(i, "", kind="image") for i in range(1, 16)]
        urls = {f"0:{i}:{i}": "data:image/jpeg;base64,x"
                for i in range(1, 16)}
        batches = bk.split_batches(msgs, urls, settings)
        self.assertGreater(len(batches), 1)
        cap = settings["max_images_per_batch"]
        for batch in batches:
            self.assertLessEqual(
                sum(1 for m in batch if bk.message_id(m) in urls), cap)

    def test_failed_batch_retries_then_partial_success(self):
        state, settings = self._settings()
        msgs = [msg(i, f"1号10 第{i}条") for i in range(1, 96)]
        # The batch containing message 40 always times out.
        opener = self._echo_opener(fail_marker="第40条", fail_times=99)
        datas, info = bk.analyze_messages(
            "supplier", "供应商甲", msgs, settings, opener=opener,
            products=state["products"])
        self.assertGreaterEqual(len(info["failed_batches"]), 1)
        failed_ids = {mid for b in info["failed_batches"]
                      for mid in b["message_ids"]}
        self.assertIn("0:40:40", failed_ids)
        kept = {d["source_message_ids"][0] for d in datas}
        self.assertTrue(kept)  # other batches kept, not zeroed
        # 无账二次识别 recovers the failed batch's other messages
        # one by one; only the always-failing message stays an
        # issue with no items.
        with_items = {d["source_message_ids"][0] for d in datas
                      if d["items"]}
        self.assertNotIn("0:40:40", with_items)
        self.assertGreater(len(kept), 50)

    def test_flaky_batch_succeeds_on_retry(self):
        state, settings = self._settings()
        msgs = [msg(i, f"1号10 第{i}条") for i in range(1, 96)]
        opener = self._echo_opener(fail_marker="第40条", fail_times=1)
        datas, info = bk.analyze_messages(
            "supplier", "供应商甲", msgs, settings, opener=opener,
            products=state["products"])
        self.assertEqual(info["failed_batches"], [])
        self.assertEqual(len(datas), 95)

    def test_context_messages_not_billed(self):
        state, settings = self._settings()
        context = [msg(1, "香港 1号10"), msg(2, "1号10")]
        msgs = [msg(3, "1号10")]
        opener = self._echo_opener()
        datas, _ = bk.analyze_messages(
            "customer", "客户甲", msgs, settings, opener=opener,
            products=state["products"], context_messages=context)
        self.assertEqual([d["source_message_ids"][0] for d in datas],
                         ["0:3:3"])
        self.assertIn("不要为这些消息出账", opener.calls[0])

    def test_timeout_default_raised_and_old_default_migrated(self):
        self.assertEqual(bk.DEFAULT_SETTINGS["timeout_seconds"], 300)
        settings = bk.normalize_settings({"timeout_seconds": 90})
        self.assertEqual(settings["timeout_seconds"], 300)
        settings = bk.normalize_settings({"timeout_seconds": 180})
        self.assertEqual(settings["timeout_seconds"], 180)

    def test_clear_resets_recognition_watermark(self):
        state, _ = self._settings()
        contact = bk.add_contact(state, "supplier", "s1", "供应商甲", None)
        contact["last_recognized_message_id"] = "0:9:9"
        contact["last_recognized_time"] = 123
        bk.clear_all(state)
        self.assertEqual(contact["last_recognized_message_id"], "")
        self.assertEqual(contact["last_recognized_time"], 0)

    def test_incremental_slice_only_new_messages(self):
        msgs = [{**msg(i, "1号10"), "create_time": 1000 + i}
                for i in range(1, 11)]
        contact = {"last_recognized_message_id": "0:7:7",
                   "last_recognized_time": 1007}
        context, new = bk.incremental_slice(msgs, contact)
        self.assertEqual([bk.message_id(m) for m in new],
                         ["0:8:8", "0:9:9", "0:10:10"])
        self.assertEqual([bk.message_id(m) for m in context],
                         ["0:5:5", "0:6:6", "0:7:7"])
        # Watermark message gone (cleared snapshot): fall back to time.
        contact["last_recognized_message_id"] = "0:99:99"
        _, new = bk.incremental_slice(msgs, contact)
        # Inclusive time fallback: same-second messages are not skipped.
        self.assertEqual(len(new), 4)
        # No watermark: everything is new.
        context, new = bk.incremental_slice(msgs, {})
        self.assertEqual((len(context), len(new)), (0, 10))
        # Nothing new.
        contact = {"last_recognized_message_id": "0:10:10",
                   "last_recognized_time": 1010}
        _, new = bk.incremental_slice(msgs, contact)
        self.assertEqual(new, [])


class DayScopeTest(unittest.TestCase):
    """Only the bookkeeping day loads/recognises; tail never skipped."""

    def _at(self, local_id, day, hms, text="1号10"):
        start, _ = bk.day_bounds(day)
        h, m, sec = (int(x) for x in hms.split(":"))
        return {**msg(local_id, text, time_str=f"{day} {hms}"),
                "create_time": start + h * 3600 + m * 60 + sec}

    def test_day_bounds_local_timezone(self):
        start, end = bk.day_bounds("2026-12-22")
        self.assertEqual(end - start, 86400)
        self.assertEqual(bk.message_day({"create_time": end - 1}),
                         "2026-12-22")   # 23:59:59 local
        self.assertEqual(bk.message_day({"create_time": end}),
                         "2026-12-23")   # 00:00:00 next day
        self.assertEqual(bk.message_day({"create_time": start}),
                         "2026-12-22")

    def test_cross_day_only_bookkeeping_day(self):
        msgs = [self._at(1, "2026-12-21", "23:59:59"),
                self._at(2, "2026-12-22", "00:00:01"),
                self._at(3, "2026-12-22", "23:59:59"),
                self._at(4, "2026-12-23", "00:00:01")]
        kept = bk.messages_on_day(msgs, "2026-12-22")
        self.assertEqual([bk.message_id(m) for m in kept],
                         ["0:2:2", "0:3:3"])

    def test_tail_batch_last_messages_recognised(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "ai",
                    "api_key": "test"}
        # 25 messages today: batches of 10/10/5, tail batch included.
        msgs = [self._at(i, "2026-12-22", f"10:{i:02d}:00",
                         f"1号10 第{i}条") for i in range(1, 26)]
        opener = BatchedRecognitionTest()._echo_opener()
        datas, info = bk.analyze_messages(
            "customer", "客户甲", msgs, settings, opener=opener,
            products=state["products"])
        self.assertEqual(info["batches"], 3)
        self.assertEqual(len(datas), 25)
        self.assertEqual(datas[-1]["source_message_ids"], ["0:25:25"])
        self.assertTrue(all(d["date"] == "2026-12-22" for d in datas))

    def test_incremental_overlap_rechecks_omitted_tail(self):
        msgs = [self._at(i, "2026-12-22", f"11:{i:02d}:00")
                for i in range(1, 16)]
        # Watermark already at the last message (model omitted the
        # last few bills last run): overlap re-checks the last batch.
        contact = {"last_recognized_message_id": "0:15:15",
                   "last_recognized_time": msgs[-1]["create_time"]}
        _, new = bk.incremental_slice(msgs, contact, overlap=10)
        self.assertEqual([bk.message_id(m) for m in new],
                         [f"0:{i}:{i}" for i in range(6, 16)])
        # New messages arriving after the watermark are included too.
        msgs.append(self._at(16, "2026-12-22", "11:16:00"))
        _, new = bk.incremental_slice(msgs, contact, overlap=10)
        self.assertEqual(bk.message_id(new[-1]), "0:16:16")


class CompletenessTest(unittest.TestCase):
    # Fictional slip with the same layout shapes (region heads,
    # dot lists, cross-line group priced at the tail).
    SLIP = ("香\n14.x20.\n31.x15\n22.09.36.11.各x10\n"
            "门\n03.16.24.38.42.06.45.\n18.29.40各x10")

    def test_region_heads_and_cross_line_group_example(self):
        # The model drops the cross-line group; the
        # deterministic backstop must restore every number.
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        opener = ai_opener([{"product": "14", "amount": 20,
                             "region": "hk",
                             "source_message_id": "0:1:1"}])
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, self.SLIP)], settings,
            opener=opener, products=state["products"])
        by_region = {d["region"]: [(i["name"], i["amount"])
                                   for i in d["items"]] for d in datas}
        self.assertEqual(by_region["hk"], [("14", 20), ("31", 15),
                                           ("22", 10), ("9", 10),
                                           ("36", 10), ("11", 10)])
        self.assertEqual(by_region["mo"],
                         [(n, 10) for n in
                          ("3", "16", "24", "38", "42", "6", "45",
                           "18", "29", "40")])

    def test_example_in_local_mode(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "analysis_mode": "local"}
        datas, _ = bk.analyze_messages(
            "supplier", "S", [msg(1, self.SLIP)], settings,
            products=state["products"])
        self.assertEqual(sum(len(d["items"]) for d in datas), 16)

    def test_uncovered_bill_message_retried_then_issue(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        calls = []
        def opener(request, timeout=None):
            calls.append(1)
            # First (batch) call recognises only msg 1; the
            # completeness retry for msg 2 succeeds.
            items = ([{"product": "1", "amount": 35, "region": "mo",
                       "source_message_id": "0:1:1"}] if len(calls) == 1
                     else [{"product": "2", "amount": 40, "region": "mo",
                            "source_message_id": "0:2:2"}])
            return ai_opener(items)(request, timeout)
        datas, _ = bk.analyze_messages(
            "customer", "张三",
            [msg(1, "1 35"), msg(2, "2 40"), msg(3, "随便聊聊")],
            settings, opener=opener, products=state["products"])
        self.assertEqual(sorted(d["items"][0]["name"] for d in datas),
                         ["1", "2"])
        # Still nothing after retry -> visible issue, never silence.
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "3 45")], settings,
            opener=ai_opener([]), products=state["products"])
        # deterministic parser covers 3 45 even if the model is empty
        self.assertEqual(datas[0]["items"][0]["name"], "3")
        # Second AI pass still nothing -> confirmed truly no bill,
        # recorded instead of a forever-retrying issue.
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "22.09.36.11")], settings,
            opener=ai_opener([]), products=state["products"])
        self.assertEqual(datas, [])
        self.assertEqual(info["no_bill_message_ids"], ["0:1:1"])
        self.assertEqual(info["retried_message_ids"], ["0:1:1"])

    def test_orphan_source_id_not_dropped(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        opener = ai_opener([{"product": "1", "amount": 35,
                             "region": "mo",
                             "source_message_id": "bogus"}])
        datas, _ = bk.analyze_messages(
            "customer", "张三", [msg(1, "1 35"), msg(2, "在吗")],
            settings, opener=opener, products=state["products"])
        self.assertEqual(datas[0]["items"][0]["name"], "1")

    def test_truncated_json_salvaged(self):
        result = bk.parse_ai_result(
            '{"items":[{"product":"1","amount":5,"region":"mo",'
            '"source_message_id":"0:1:1"},{"product":"2","am')
        self.assertEqual(len(result["items"]), 1)


class MustBillAndResetTest(unittest.TestCase):
    """必须出账提示词/空账重试、重置未识别、单条与无账二次识别。"""

    def test_prompt_must_bill_even_when_customised(self):
        state = bk.normalize_state(None)
        self.assertIn("必须出账", bk.DEFAULT_RECOGNITION_PROMPT)
        settings = {**state["settings"],
                    "prompt_recognition": "自定义提示词"}
        prompt = bk.build_prompt(settings, state["products"])
        self.assertIn("【必须出账，不许空账】", prompt)
        self.assertIn("items就不许为空", prompt)

    def test_empty_items_response_retried_with_hard_demand(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        calls, purposes = [], []
        entries = []
        old_sink = bk.API_HISTORY_SINK
        bk.API_HISTORY_SINK = entries.append
        try:
            def opener(request, timeout=None):
                calls.append(json.loads(request.data.decode())["messages"][-1]["content"][-1]["text"])
                items = ([] if len(calls) == 1 else
                         [{"product": "1", "amount": 35, "region": "mo",
                           "source_message_id": "0:7:7"}])
                return ai_opener(items)(request, timeout)
            datas, info = bk.analyze_messages(
                "customer", "张三", [msg(7, "", kind="image")], settings,
                image_urls={"0:7:7": "data:image/jpeg;base64,x"},
                opener=opener, products=state["products"])
        finally:
            bk.API_HISTORY_SINK = old_sink
        self.assertEqual(len(calls), 2)
        self.assertIn("必须出账", calls[1])
        self.assertEqual(info["empty_retries"], 1)
        self.assertEqual(datas[0]["items"][0]["name"], "1")
        purposes = [e["purpose"] for e in entries]
        self.assertIn("recognize_retry", purposes)

    def test_reset_recognition_clears_bills_and_status(self):
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "customer", "s1", "客户甲", "scope")
        other = bk.add_contact(state, "supplier", "s2", "供应商甲", "scope")
        contact.update(recognition_status="recognized",
                       last_analyzed_at=123,
                       last_recognized_message_id="0:9:9",
                       last_recognized_time=999,
                       no_bill_message_ids=["0:1:1"])
        state["bills"] = [
            {"id": "b1", "role": "customer", "contact_id": contact["id"],
             "date": "2026-12-23", "items": []},
            {"id": "adj", "role": "supplier", "contact_id": contact["id"],
             "date": "2026-12-23", "items": [], "adjustment_for": "b1",
             "source_kind": "adjustment"},
            {"id": "old", "role": "customer", "contact_id": contact["id"],
             "date": "2026-12-22", "items": []},
            {"id": "sup", "role": "supplier", "contact_id": other["id"],
             "date": "2026-12-23", "items": []},
        ]
        removed = bk.reset_recognition(
            state, [contact["id"]], day="2026-12-23",
            status="recognizing")
        self.assertEqual(removed, 2)  # bill + its adjustment
        self.assertEqual([b["id"] for b in state["bills"]],
                         ["old", "sup"])
        self.assertEqual(contact["recognition_status"], "recognizing")
        self.assertEqual(contact["last_recognized_message_id"], "")
        self.assertEqual(contact["no_bill_message_ids"], [])
        # Clear resets every contact to 未识别.
        bk.clear_all(state)
        self.assertTrue(all(c["recognition_status"] == "unrecognized"
                            for c in state["contacts"]))
        self.assertEqual(state["bills"], [])

    def test_clear_message_bills_only_that_message(self):
        # Single-message re-recognition clears that message's old
        # bills first (edited/confirmed/void included, adjustment
        # follows), other messages' bills stay.
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "customer", "s1", "客户甲", "scope")
        state["bills"] = [
            {"id": "b1", "role": "customer", "contact_id": contact["id"],
             "date": "2026-12-23", "items": [], "edited": True,
             "confirmed": True, "source_message_ids": ["0:1:1"]},
            {"id": "adj", "role": "supplier", "contact_id": contact["id"],
             "date": "2026-12-23", "items": [], "adjustment_for": "b1",
             "source_kind": "adjustment", "source_message_ids": ["adj"]},
            {"id": "b2", "role": "customer", "contact_id": contact["id"],
             "date": "2026-12-23", "items": [],
             "source_message_ids": ["0:2:2"]},
        ]
        removed = bk.clear_message_bills(state, contact["id"], "0:1:1")
        self.assertEqual(removed, 2)
        self.assertEqual([b["id"] for b in state["bills"]], ["b2"])
        self.assertEqual(
            bk.clear_message_bills(state, contact["id"], "0:9:9"), 0)

    def test_recognition_clears_old_bills_before_starting(self):
        # Every recognition entry clears first: single contact and
        # batch reset the day's bills (edited/confirmed included)
        # before the inner recognition runs, failure stays 未识别.
        from pathlib import Path
        source = Path("core/service.py").read_text(encoding="utf-8")
        start = source.index("    def _analyze_contact(self")
        end = source.index("    def _analyze_contact_inner", start)
        body = source[start:end]
        self.assertLess(body.index("bk.reset_recognition"),
                        body.index("self._analyze_contact_inner"))
        self.assertLess(body.index("bk.clear_message_bills"),
                        body.index("self._analyze_contact_inner"))
        self.assertIn("live['recognition_status'] = 'unrecognized'",
                      body)
        self.assertNotIn("if full:", body)
        start = source.index("    def bookkeeping_analyze_all")
        end = source.index("        def work(contact):", start)
        self.assertIn("bk.reset_recognition", source[start:end])
        self.assertNotIn("if payload.get('full'):", source[start:end])
        # Edited/confirmed bills are cleared too; learning examples
        # survive a reset.
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "customer", "s1", "客户甲", "scope")
        state["learning_examples"] = [{"text": "28x30"}]
        state["bills"] = [
            {"id": "b1", "role": "customer", "contact_id": contact["id"],
             "date": "2026-12-23", "items": [], "edited": True,
             "confirmed": True, "source_message_ids": ["0:1:1"]}]
        bk.reset_recognition(state, [contact["id"]], day="2026-12-23",
                             status="recognizing")
        self.assertEqual(state["bills"], [])
        self.assertEqual(state["learning_examples"], [{"text": "28x30"}])
        self.assertEqual(contact["recognition_status"], "recognizing")

    def test_no_bill_second_pass_then_confirmed_not_retried(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        calls = []
        def opener(request, timeout=None):
            calls.append(1)
            return ai_opener([])(request, timeout)
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "22.09.36.11")], settings,
            opener=opener, products=state["products"])
        self.assertEqual(datas, [])
        self.assertEqual(info["no_bill_message_ids"], ["0:1:1"])
        self.assertGreaterEqual(len(calls), 2)  # batch + second pass
        # Confirmed marks stop the retry loop on later runs.
        calls.clear()
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "22.09.36.11")], settings,
            opener=opener, products=state["products"],
            confirmed_no_bill_ids=["0:1:1"])
        self.assertEqual(datas, [])
        self.assertEqual(info["retried_message_ids"], [])
        self.assertEqual(info["no_bill_message_ids"], [])

    def test_single_message_recognition_purpose_and_no_bill(self):
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        entries = []
        old_sink = bk.API_HISTORY_SINK
        bk.API_HISTORY_SINK = entries.append
        try:
            datas, info = bk.analyze_messages(
                "customer", "张三", [msg(3, "22.09.36.11")], settings,
                opener=ai_opener([]), products=state["products"],
                context_messages=[msg(2, "门")], single=True,
                confirmed_no_bill_ids=["0:3:3"])
        finally:
            bk.API_HISTORY_SINK = old_sink
        # Explicit single re-recognition ignores the confirmed mark,
        # retries once more, and re-confirms no bill.
        self.assertEqual(datas, [])
        self.assertEqual(info["no_bill_message_ids"], ["0:3:3"])
        purposes = [e["purpose"] for e in entries]
        self.assertIn("recognize_single", purposes)
        self.assertIn("recognize_retry", purposes)
        labels = {e["purpose"]: e["purpose_label"] for e in entries}
        self.assertEqual(labels["recognize_single"], "单条重识别")
        self.assertEqual(labels["recognize_retry"], "无账重试识别")


class UncertainRotationTest(unittest.TestCase):
    """不确定再识别 + 模型轮换：再识别/重试换另一个模型。"""

    def settings(self, model2=True):
        raw = {"api_key": "k1", "model": "m1"}
        if model2:
            raw.update(model_2="m2", api_key_2="k2")
        return bk.normalize_settings(raw)

    def opener(self, replies):
        """replies: model -> list of item-lists (or Exception)."""
        calls = []
        queues = {model: list(queue) for model, queue in replies.items()}
        def opener(request, timeout=None):
            body = json.loads(request.data.decode())
            calls.append(body["model"])
            queue = queues[body["model"]]
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(reply, Exception):
                raise reply
            items, issues = reply if isinstance(reply, tuple) \
                else (reply, [])
            return ai_opener(items, issues)(request, timeout)
        opener.calls = calls
        return opener

    def item(self, product="12", amount=35, uncertain=False, reason=""):
        return {"product": product, "amount": amount, "region": "mo",
                "uncertain": uncertain, "reason": reason,
                "source_message_id": "0:1:1"}

    def analyze_image(self, opener, settings=None, **kwargs):
        state = bk.normalize_state(None)
        return bk.analyze_messages(
            "customer", "张三", [msg(1, "", kind="image")],
            settings or self.settings(),
            image_urls={"0:1:1": "data:image/jpeg;base64,x"},
            opener=opener, products=state["products"], **kwargs)

    def test_uncertain_rerecognised_by_other_model_agreement_settles(self):
        entries = []
        old_sink = bk.API_HISTORY_SINK
        bk.API_HISTORY_SINK = entries.append
        try:
            opener = self.opener({
                "m1": [[self.item(uncertain=True, reason="看不清")]],
                "m2": [[self.item()]]})
            datas, info = self.analyze_image(opener)
        finally:
            bk.API_HISTORY_SINK = old_sink
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertEqual(datas[0]["items"][0]["problem"], "")
        self.assertEqual(datas[0]["recognized_by"], 2)
        self.assertIn("一致", datas[0]["recognition_note"])
        self.assertEqual(info["uncertain_retried_message_ids"], ["0:1:1"])
        self.assertEqual(info["uncertain_resolved_message_ids"], ["0:1:1"])
        self.assertEqual(info["model_by_message"], {"0:1:1": 2})
        uncertain = [e for e in entries
                     if e["purpose"] == "recognize_uncertain"]
        self.assertEqual(len(uncertain), 1)
        self.assertEqual(uncertain[0]["purpose_label"], "不确定再识别")
        self.assertEqual(uncertain[0]["model_slot"], 2)
        self.assertEqual(uncertain[0]["model_label"], "模型2")
        self.assertEqual(uncertain[0]["model"], "m2")

    def test_uncertain_second_pass_fuller_is_adopted(self):
        opener = self.opener({
            "m1": [[self.item(uncertain=True, reason="看不清")]],
            "m2": [[self.item(), self.item("13", 40)]]})
        datas, info = self.analyze_image(opener)
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertEqual([i["name"] for i in datas[0]["items"]],
                         ["12", "13"])
        self.assertEqual(sum(i["amount"] for i in datas[0]["items"]), 75)
        self.assertIn("更完整", datas[0]["recognition_note"])
        self.assertEqual(info["uncertain_resolved_message_ids"], ["0:1:1"])

    def test_uncertain_conflict_keeps_first_and_both_notes(self):
        opener = self.opener({
            "m1": [[self.item(uncertain=True, reason="看不清")]],
            "m2": [[self.item(amount=30, uncertain=True,
                              reason="也看不清")]]})
        datas, info = self.analyze_image(opener)
        # Conflicting amount for the same product: never double-count.
        self.assertEqual(len(datas[0]["items"]), 1)
        self.assertEqual(datas[0]["items"][0]["amount"], 35)
        self.assertIn("看不清", datas[0]["items"][0]["problem"])
        self.assertIn("仍不确定", datas[0]["recognition_note"])
        self.assertIn("12=30", datas[0]["recognition_note"])
        self.assertEqual(info["uncertain_resolved_message_ids"], [])

    def test_uncertain_disjoint_union_no_double_count(self):
        opener = self.opener({
            "m1": [[self.item(uncertain=True, reason="看不清")]],
            "m2": [[self.item("13", 40)]]})
        datas, _info = self.analyze_image(opener)
        self.assertEqual(sorted(i["name"] for i in datas[0]["items"]),
                         ["12", "13"])
        self.assertEqual(sum(i["amount"] for i in datas[0]["items"]), 75)
        self.assertIn("合并", datas[0]["recognition_note"])

    def test_missing_amount_and_unknown_product_rerecognised(self):
        opener = self.opener({
            "m1": [[self.item(amount=None)]],
            "m2": [[self.item()]]})
        datas, _info = self.analyze_image(opener)
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertEqual(datas[0]["items"][0]["amount"], 35)
        self.assertEqual(datas[0]["items"][0]["problem"], "")
        opener = self.opener({
            "m1": [[self.item("不存在的产品", 10)]],
            "m2": [[self.item()]]})
        datas, _info = self.analyze_image(opener)
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertEqual(datas[0]["items"][0]["name"], "12")
        self.assertEqual(datas[0]["issues"], [])

    def test_uncertain_second_pass_failure_keeps_first(self):
        state, _wheel = state_with_car()
        opener = self.opener({
            "m1": [[{"product": "轮子", "amount": 35, "region": "mo",
                     "uncertain": True, "reason": "看不清",
                     "source_message_id": "0:1:1"}]],
            "m2": [RuntimeError("接口挂了")]})
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "随便 轮子")], self.settings(),
            opener=opener, products=state["products"])
        self.assertEqual(datas[0]["items"][0]["name"], "轮子")
        self.assertIn("看不清", datas[0]["items"][0]["problem"])
        self.assertIn("失败", datas[0]["recognition_note"])
        self.assertEqual(info["uncertain_resolved_message_ids"], [])

    def test_single_rerecognition_alternates_models(self):
        opener = self.opener({"m1": [[self.item()]],
                              "m2": [[self.item()]]})
        _datas, info = self.analyze_image(
            opener, single=True, last_model_by_message={"0:1:1": 1})
        self.assertEqual(opener.calls, ["m2"])
        _datas, info = self.analyze_image(
            opener, single=True,
            last_model_by_message=info["model_by_message"])
        self.assertEqual(opener.calls, ["m2", "m1"])
        # No history: first recognition keeps the role split.
        _datas, _info = self.analyze_image(opener, single=True)
        self.assertEqual(opener.calls, ["m2", "m1", "m1"])

    def test_empty_and_no_bill_retries_rotate(self):
        # Empty hard retry: model 1 empty -> model 2 must bill.
        opener = self.opener({"m1": [[]], "m2": [[self.item()]]})
        datas, info = self.analyze_image(opener)
        self.assertEqual(opener.calls, ["m1", "m2"])
        self.assertEqual(info["empty_retries"], 1)
        self.assertEqual(datas[0]["recognized_by"], 2)
        # No-bill second pass also goes to the other model.
        state = bk.normalize_state(None)
        opener = self.opener({"m1": [[]], "m2": [[]]})
        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "22.09.36.11")],
            self.settings(), opener=opener, products=state["products"])
        self.assertEqual(datas, [])
        self.assertEqual(opener.calls[:2], ["m1", "m2"])
        self.assertEqual(info["no_bill_message_ids"], ["0:1:1"])

    def test_no_model2_falls_back_and_history_says_so(self):
        entries = []
        old_sink = bk.API_HISTORY_SINK
        bk.API_HISTORY_SINK = entries.append
        try:
            opener = self.opener({
                "m1": [[self.item(uncertain=True, reason="看不清")],
                       [self.item()]]})
            datas, info = self.analyze_image(
                opener, settings=self.settings(model2=False))
        finally:
            bk.API_HISTORY_SINK = old_sink
        self.assertEqual(opener.calls, ["m1", "m1"])
        self.assertEqual(datas[0]["items"][0]["problem"], "")
        self.assertEqual(datas[0]["recognized_by"], 1)
        # Rotation state still alternates on the requested slot.
        self.assertEqual(info["model_by_message"], {"0:1:1": 2})
        uncertain = [e for e in entries
                     if e["purpose"] == "recognize_uncertain"][0]
        self.assertEqual(uncertain["model_slot"], 2)
        self.assertIn("未配置，实际用模型1", uncertain["model_label"])
        self.assertEqual(uncertain["model"], "m1")


class ApiHistoryTest(unittest.TestCase):
    def test_history_recorded_without_key(self):
        entries = []
        old_sink = bk.API_HISTORY_SINK
        bk.API_HISTORY_SINK = entries.append
        try:
            settings = bk.normalize_settings(
                {"api_key": "sk-secret-key", "model": "deepseek-flash"})
            def opener(request, timeout=None):
                body = {"choices": [{"message": {"content": "正常"}}],
                        "usage": {"prompt_tokens": 11,
                                  "completion_tokens": 2,
                                  "total_tokens": 13}}
                return FakeResponse(json.dumps(body).encode())
            reply = bk.chat_completion(
                settings,
                [{"role": "user", "content": [
                    {"type": "text", "text": "识别"},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + "A" * 5000}}]}],
                opener=opener, purpose="recognize_supplier")
        finally:
            bk.API_HISTORY_SINK = old_sink
        self.assertEqual(reply, "正常")
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["purpose_label"], "供应商识别")
        self.assertEqual(entry["usage"]["total_tokens"], 13)
        self.assertTrue(entry["ok"])
        self.assertNotIn("sk-secret-key", json.dumps(entry))
        self.assertNotIn("A" * 100, entry["request"])
        self.assertIn("已省略", entry["request"])

    def test_clear_clears_history(self):
        state = bk.normalize_state(None)
        state["api_history"] = [{"id": "x"}]
        bk.clear_all(state)
        self.assertEqual(state["api_history"], [])


class ConcurrencyTest(unittest.TestCase):
    def test_batch_concurrency_setting(self):
        import re as _re
        import threading as _threading
        import time as _time
        state = bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test",
                    "concurrency": 6, "batch_size": 10}
        lock = _threading.Lock()
        active = {"now": 0, "max": 0}
        def opener(request, timeout=None):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            _time.sleep(0.05)
            text = request.data.decode()
            ids = sorted(set(_re.findall(r"\[0:(\d+):\d+\]", text)),
                         key=int)
            items = [{"product": "1", "amount": 5, "region": "mo",
                      "source_message_id": f"0:{i}:{i}"} for i in ids]
            with lock:
                active["now"] -= 1
            return ai_opener(items)(request, timeout)
        messages = [msg(i, "1 5") for i in range(1, 61)]
        datas, info = bk.analyze_messages(
            "customer", "张三", messages, settings, opener=opener,
            products=state["products"])
        self.assertEqual(info["batches"], 6)
        self.assertEqual(len(datas), 60)
        self.assertGreater(active["max"], 4)


class AuditFixV443Test(unittest.TestCase):
    """2026-12-23 audit: union-key normalisation, package expansion,
    non-bill lines, salvage array bounds, revision clamp, report
    escaping and suppressed-bill settlement totals."""

    def analyze(self, text, ai_items, state=None):
        state = state or bk.normalize_state(None)
        settings = {**state["settings"], "api_key": "test"}
        items = [{**item, "source_message_id": "0:1:1"}
                 for item in ai_items]
        datas, _ = bk.analyze_messages(
            "customer", "客户甲", [msg(1, text)], settings,
            opener=ai_opener(items), products=state["products"])
        return datas

    @staticmethod
    def total(datas):
        return sum(item["amount"] for data in datas
                   for item in data["items"])

    def test_ai_region_missing_or_chinese_not_double_counted(self):
        for region in (None, "香港", "hk"):
            ai = [{"product": n, "amount": 5} for n in ("3", "16")]
            if region:
                for item in ai:
                    item["region"] = region
            datas = self.analyze("香\n03.16各5", ai)
            self.assertEqual([(d["region"], self.total([d]))
                              for d in datas], [("hk", 10)], region)
        # Mixed heads, model omits region entirely: each item lands
        # in its own slip region, nothing doubled.
        datas = self.analyze("香\n03各5\n门\n16各5",
                             [{"product": "3", "amount": 5},
                              {"product": "16", "amount": 5}])
        self.assertEqual([(d["region"], self.total([d])) for d in datas],
                         [("hk", 5), ("mo", 5)])
        # Explicit slip head wins over a wrong AI region.
        datas = self.analyze("香\n03.16各5",
                             [{"product": n, "amount": 5, "region": "mo"}
                              for n in ("3", "16")])
        self.assertEqual([(d["region"], self.total([d])) for d in datas],
                         [("hk", 10)])

    def test_sum_parity_equivalent_names(self):
        for text, ai_name in (("合单x5", "合数单"), ("合数单x5", "合单"),
                              ("合双x5", "合数双"), ("合数双x5", "合双")):
            datas = self.analyze(text, [{"product": ai_name, "amount": 5,
                                         "region": "mo"}])
            self.assertEqual(self.total(datas),
                             125 if "单" in text else 120, text)
            self.assertEqual([i["name"] for d in datas for i in d["items"]],
                             ["合单" if "单" in text else "合双"], text)
        state = bk.normalize_state(None)
        products = state["products"]
        customer = {"region": "mo",
                    "items": [bk.make_bill_item(products, "合单", 5)]}
        supplier = {"region": "mo",
                    "items": [bk.make_bill_item(products, "合数单", 5)],
                    "previous_recognition": {
                        "region": "mo",
                        "items": [bk.make_bill_item(products, "合数单", 5)]}}
        self.assertEqual(bk.pair_difference(customer, supplier), "")
        self.assertEqual(bk.bill_signature(customer),
                         bk.bill_signature(supplier))
        # Catalog fallback: 合单 deleted, 合数单 kept -> bills land on
        # the surviving product instead of becoming issues.
        kept = [p for p in products if p["name"] != "合单"]
        self.assertEqual(bk.mark_six_product_name(kept, "合单"), "合数单")
        self.assertEqual(bk.mark_six_product_name(kept, "合数单"), "合数单")
        # A 独特 configuration on 合数单 still matches a 合单 bill item.
        special = bk.product_by_name(products, "合数单")
        state["settings"]["special_products"] = [
            {"product_id": special["id"], "region": "mo",
             "kind": "special", "qty": 2}]
        bill = {"region": "mo", "issues": [],
                "items": [bk.make_bill_item(products, "合单", 5)]}
        self.assertEqual(bk.bill_total(state["settings"], products, bill),
                         250)

    def test_ai_amount_types_normalised_not_crashing(self):
        for amount in ("5.0", 5.0, "5", 4.6, -5):
            datas = self.analyze(
                "03.16各5",
                [{"product": n, "amount": amount, "region": "mo"}
                 for n in ("3", "16")])
            self.assertEqual(self.total(datas), 10, repr(amount))
        # Non-numeric amount degrades to a visible issue, no crash.
        state = bk.normalize_state(None)
        items, issues = bk._finish_items(
            state["products"],
            [{"product": "3", "amount": "abc"}], [])
        self.assertEqual(items, [])
        self.assertEqual(len(issues), 1)
        self.assertIn("无法识别", issues[0]["reason"])

    def test_package_vs_expanded_numbers_union(self):
        # Model expanded the package into its numbers.
        datas = self.analyze(
            "8尾各5",
            [{"product": n, "amount": 5, "region": "mo"}
             for n in ("8", "18", "28", "38", "48")])
        self.assertEqual(self.total(datas), 25)
        # Model returned a package for plain numbers: the numbers
        # must not be appended again on top of the package.
        datas = self.analyze(
            "6.16.26各15",
            [{"product": "6尾", "amount": 15, "region": "mo"}])
        self.assertEqual(self.total(datas), 75)
        # Partial overlap: only the uncovered numbers are restored.
        datas = self.analyze(
            "8尾各5",
            [{"product": n, "amount": 5, "region": "mo"}
             for n in ("8", "18", "28")])
        self.assertEqual(self.total(datas), 25)
        self.assertEqual(sorted(i["name"] for d in datas
                                for i in d["items"]),
                         ["18", "28", "38", "48", "8"])

    def test_non_bill_lines_do_not_block_deterministic_restore(self):
        ai = [{"product": n, "amount": 5, "region": "mo"}
              for n in ("3", "16")]  # model dropped the second line
        for tail in ("合计30", "谢谢", "共30元", "总计：30元"):
            datas = self.analyze(f"03.16各5\n06.45各10\n{tail}", ai)
            self.assertEqual(self.total(datas), 30, tail)
        datas = self.analyze("张三\n03.16各5\n06.45各10", ai)
        self.assertEqual(self.total(datas), 30)
        datas = self.analyze("03.16各5（合计10）", ai)
        self.assertEqual(self.total(datas), 10)

    def test_combined_package_writings(self):
        state = bk.normalize_state(None)
        products = state["products"]
        cases = {
            "尾大小各5": [("尾大", 5), ("尾小", 5)],
            "合单双各5": [("合单", 5), ("合双", 5)],
            "合数单双各5": [("合单", 5), ("合双", 5)],
            "合尾3各5": [("3合尾", 5)],
            "0-4头各5": [(f"{head}头", 5) for head in range(5)],
        }
        for text, expected in cases.items():
            raw = bk.deterministic_raw_items(
                {"kind": "text", "text": text}, products)
            self.assertEqual([(r["product"], r["amount"]) for r in raw],
                             expected, text)
            self.assertTrue(bk.looks_like_bill(
                {"kind": "text", "text": text}), text)
        prompt = bk.build_prompt(state["settings"], products)
        for phrase in ("尾大小各5", "合单双各5", "合尾3各5", "0-4头各5",
                       "不要填合数单/合数双"):
            self.assertIn(phrase, prompt)

    def test_salvage_stops_at_array_end(self):
        result = bk.parse_ai_result(
            '{"items":[{"product":"5","amount":5,'
            '"source_message_id":"m1"}],'
            '"issues":[{"label":"x","reason":"y",'
            '"source_message_id":"m1"}],'
            '"texts":[{"source_message_id":"m1",'
            '"recognized_text":"05各5')
        self.assertEqual([i["product"] for i in result["items"]], ["5"])
        self.assertEqual([i["label"] for i in result["issues"]], ["x"])
        self.assertEqual(result["texts"], [])

    def test_folk_packages_revision_round_trip(self):
        import copy
        state = bk.normalize_state(None)
        self.assertEqual(state["settings"]["folk_packages_revision"], 3)
        tail = bk.product_by_name(state["products"], "8尾")
        bk.delete_product(state, tail["id"])
        reloaded = bk.normalize_state(copy.deepcopy(state))
        self.assertEqual(reloaded["settings"]["folk_packages_revision"], 3)
        self.assertIsNone(bk.product_by_name(reloaded["products"], "8尾"))

    def test_report_html_escapes_comment_script(self):
        state = bk.normalize_state(None)
        day = "2026-12-23"
        state["bills"] = [{
            "id": "b1", "contact_id": "c1", "role": "customer",
            "display": "客户甲", "date": day, "region": "mo",
            "source_text": "<!--<script>", "recognized_text": "<!--<script>",
            "source_time": day + " 10:00:00", "source_kind": "text",
            "void": False,
            "items": [{"name": "8", "amount": 100, "includes": [],
                       "problem": ""}],
            "issues": []}]
        html = bk.render_report_html(state, day)
        self.assertNotIn("<!--<script>", html)
        self.assertIn("\\u003c!--\\u003cscript>", html)

    def test_suppressed_bill_unique_adjustment_not_in_settlement(self):
        state = bk.normalize_state(None)
        day = "2026-12-23"
        special = bk.product_by_name(state["products"], "8")
        state["settings"]["special_products"] = [
            {"product_id": special["id"], "region": "mo",
             "kind": "special", "qty": -2}]

        def bill(bill_id, **extra):
            return {"id": bill_id, "contact_id": "c1", "role": "customer",
                    "display": "客户甲", "date": day, "region": "mo",
                    "source_text": "8号100", "recognized_text": "8号100",
                    "source_time": day + " 10:00:00",
                    "source_kind": "text", "void": False,
                    "items": [{"name": "8", "amount": 100, "includes": [],
                               "problem": ""}],
                    "issues": [], **extra}
        state["bills"] = [bill("b1"), bill("b2", dup_suppressed=True)]
        data = bk.excel_data(state, day)
        column = data["final"]["columns"][0]
        self.assertEqual(column["settlement_total"],
                         data["final"]["customer"])
        self.assertEqual(column["settlement_total"], -200)
        self.assertEqual(len(column["adjustments"]), 1)


class BackgroundRecognitionTest(unittest.TestCase):
    """切换菜单不打断识别: recognition runs on backend threads."""

    def make_service(self):
        import ctypes
        import sys
        import threading
        from unittest.mock import MagicMock
        # The service module pulls Windows-only dependencies
        # (psutil/Cryptodome/ctypes.windll); stub them on Linux so
        # the background-job logic can be unit-tested here.
        if not hasattr(ctypes, "windll"):
            ctypes.windll = MagicMock()
        for name in ("psutil", "Cryptodome", "Cryptodome.Cipher",
                     "Cryptodome.Util", "Cryptodome.Util.Padding",
                     "imageio_ffmpeg", "pysilk", "pilk", "pyzipper",
                     "webview", "clr_loader", "pythonnet"):
            sys.modules.setdefault(name, MagicMock())
        from core.service import Service
        service = object.__new__(Service)
        service.lock = threading.RLock()
        state = bk.normalize_state(None)
        contact = bk.add_contact(state, "customer", "s1", "客户甲", "scope")
        state["bills"] = [{
            "id": "old", "role": "customer", "contact_id": contact["id"],
            "date": bk.today(), "items": [],
            "source_message_ids": ["0:1:1"]}]
        service.config = {"bookkeeping": state}
        service._bk_progress = {}
        service._bk_jobs = {}
        service._bk_jobs_lock = threading.Lock()
        service._bk_parse_lock = threading.Lock()
        service.saved = 0
        service.save = lambda reconcile=True: setattr(
            service, "saved", service.saved + 1)
        service.bookkeeping_state = lambda: {
            "contacts": [dict(c) for c in state["contacts"]],
            "bills": list(state["bills"])}
        return service, state, contact

    def wait_job(self, service, job_id):
        service._bk_jobs[job_id]["thread"].join(timeout=10)
        return service._bk_jobs[job_id]

    def test_analyze_returns_immediately_and_survives_unmount(self):
        import threading
        service, state, contact = self.make_service()
        started, release = threading.Event(), threading.Event()
        calls = []

        def fake_analyze(payload, auto_review=True, pre_cleared=False,
                         prepared=False):
            calls.append(payload)
            started.set()
            release.wait(timeout=10)
            state["bills"].append({
                "id": "new", "role": "customer",
                "contact_id": contact["id"], "items": []})
            contact["recognition_status"] = "recognized"
            service.save()
            return {"found": 1, "bills_recorded": 1, "bills": state["bills"]}

        service._analyze_contact = fake_analyze
        result = service.bookkeeping_analyze({"contact_id": contact["id"]})
        # Returned at once with a job id; old bills already cleared
        # and the list shows 识别中 before recognition finishes.
        self.assertTrue(result["job_id"])
        self.assertFalse(result["already_running"])
        self.assertTrue(started.wait(timeout=5))
        self.assertEqual(state["bills"], [])
        self.assertEqual(contact["recognition_status"], "recognizing")
        # Page unmounts (menu switch): a fresh progress query still
        # sees the running job; a repeat click does not double-run.
        progress = service.bookkeeping_progress()
        self.assertEqual(progress["analyze_jobs"][0]["status"], "running")
        again = service.bookkeeping_analyze({"contact_id": contact["id"]})
        self.assertTrue(again["already_running"])
        self.assertEqual(again["job_id"], result["job_id"])
        release.set()
        job = self.wait_job(service, result["job_id"])
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["result"]["bills_recorded"], 1)
        self.assertNotIn("bills", job["result"])  # summary only
        self.assertEqual([b["id"] for b in state["bills"]], ["new"])
        self.assertEqual(len(calls), 1)
        done = service.bookkeeping_progress()["analyze_jobs"][0]
        self.assertEqual(done["status"], "completed")
        self.assertTrue(done["finished_at"])

    def test_failed_job_persists_unrecognized_with_reason(self):
        service, state, contact = self.make_service()

        def boom(payload, auto_review=True, pre_cleared=False,
                 prepared=False):
            raise ValueError("模型接口超时")

        service._analyze_contact = boom
        result = service.bookkeeping_analyze({"contact_id": contact["id"]})
        job = self.wait_job(service, result["job_id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("模型接口超时", job["error"])
        self.assertEqual(contact["recognition_status"], "unrecognized")
        self.assertIn("模型接口超时", contact["recognition_error"])
        self.assertGreater(service.saved, 0)
        self.assertEqual(state["bills"], [])  # no stale bills remain

    def test_different_targets_run_concurrently(self):
        import threading
        service, state, contact = self.make_service()
        other = bk.add_contact(state, "supplier", "s2", "供应商甲", "scope")
        release = threading.Event()
        both_started = []
        lock = threading.Lock()

        def fake_analyze(payload, auto_review=True, pre_cleared=False,
                         prepared=False):
            with lock:
                both_started.append(payload["contact_id"])
            release.wait(timeout=10)
            return {"found": 0, "bills_recorded": 0}

        service._analyze_contact = fake_analyze
        first = service.bookkeeping_analyze({"contact_id": contact["id"]})
        second = service.bookkeeping_analyze({"contact_id": other["id"]})
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertFalse(second["already_running"])
        for _ in range(100):
            if len(both_started) == 2:
                break
            threading.Event().wait(0.05)
        self.assertEqual(len(both_started), 2)
        release.set()
        self.wait_job(service, first["job_id"])
        self.wait_job(service, second["job_id"])

    def test_parse_all_background_and_scheduled_waits(self):
        service, state, contact = self.make_service()
        service.sync_sessions = lambda manual=True: {"skipped": True}
        service._bookkeeping_analyze_all_sync = (
            lambda payload, pre_cleared=False: {
                "results": [{"contact_id": contact["id"],
                             "display": "客户甲", "found": 2,
                             "bills_recorded": 1, "problems": 0,
                             "failed_batches": []}],
                "found": 2, "bills_recorded": 1})
        result = service.bookkeeping_parse_all({})
        self.assertTrue(result["job_id"])
        job = self.wait_job(service, result["job_id"])
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["result"]["succeeded"], 1)
        # Scheduled run waits and returns the summary for the record.
        summary = service.bookkeeping_parse_all({"scheduled": True})
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["bills_recorded"], 1)

    def test_overlapping_noncovering_job_raises_not_swallowed(self):
        # 解析全部/批量识别撞上单会话识别: the running job does not
        # cover them, so they must fail loudly BEFORE clearing old
        # bills instead of returning already_running (UI said 正在解析
        # while the other sessions silently never ran).
        import threading
        from core.service import BkJobBusy
        service, state, contact = self.make_service()
        other = bk.add_contact(state, "customer", "s2", "供应商甲", "scope")
        state["bills"].append({
            "id": "other-old", "role": "customer",
            "contact_id": other["id"], "date": bk.today(), "items": [],
            "source_message_ids": ["0:2:2"]})
        started, release = threading.Event(), threading.Event()

        def fake_analyze(payload, auto_review=True, pre_cleared=False,
                         prepared=False):
            started.set()
            release.wait(timeout=10)
            return {"found": 1, "bills_recorded": 1}

        service._analyze_contact = fake_analyze
        first = service.bookkeeping_analyze({"contact_id": contact["id"]})
        self.assertTrue(started.wait(timeout=5))
        with self.assertRaises(BkJobBusy):
            service.bookkeeping_parse_all({})
        with self.assertRaises(BkJobBusy):
            service.bookkeeping_analyze_all({"role": "customer"})
        # The other contact's old bills were not cleared for work
        # that never started, and its status is untouched.
        self.assertEqual([b["id"] for b in state["bills"]], ["other-old"])
        self.assertNotEqual(other["recognition_status"], "recognizing")
        # A repeat click the running job DOES cover still dedupes.
        again = service.bookkeeping_analyze({"contact_id": contact["id"]})
        self.assertTrue(again["already_running"])
        release.set()
        self.wait_job(service, first["job_id"])

    def test_scheduled_parse_waits_for_manual_then_runs_full(self):
        # 21:30 定时解析撞上手动单识别: wait, then run the full parse
        # and return its summary (not the manual job's result, which
        # used to crash the scheduler summary and skip tonight).
        import threading
        service, state, contact = self.make_service()
        started, release = threading.Event(), threading.Event()

        def fake_analyze(payload, auto_review=True, pre_cleared=False,
                         prepared=False):
            started.set()
            release.wait(timeout=10)
            return {"found": 1, "bills_recorded": 1}

        service._analyze_contact = fake_analyze
        service.sync_sessions = lambda manual=True: {"skipped": True}
        seen = {}

        def fake_all(payload, pre_cleared=False):
            seen["payload"] = payload
            seen["pre_cleared"] = pre_cleared
            return {"results": [{"contact_id": contact["id"],
                                 "display": "客户甲", "found": 2,
                                 "bills_recorded": 1, "problems": 0,
                                 "failed_batches": []}],
                    "found": 2, "bills_recorded": 1}

        service._bookkeeping_analyze_all_sync = fake_all
        first = service.bookkeeping_analyze({"contact_id": contact["id"]})
        self.assertTrue(started.wait(timeout=5))
        outcome = {}
        thread = threading.Thread(target=lambda: outcome.update(
            summary=service.bookkeeping_parse_all({"scheduled": True})))
        thread.start()
        threading.Event().wait(0.3)
        self.assertTrue(thread.is_alive())  # waiting, not swallowed
        release.set()
        thread.join(timeout=10)
        self.wait_job(service, first["job_id"])
        self.assertEqual(outcome["summary"]["succeeded"], 1)
        self.assertEqual(outcome["summary"]["sessions"], 1)
        # Day + targets pinned to what prepare cleared.
        self.assertEqual(seen["payload"]["contact_ids"], [contact["id"]])
        self.assertEqual(seen["payload"]["day"], bk.today())
        self.assertTrue(seen["pre_cleared"])

    def test_supplement_not_swallowed_by_running_recognition(self):
        # 补充说明撞上同联系人识别中: raise busy so the frontend keeps
        # the supplement text instead of clearing it as if submitted.
        import threading
        from core.service import BkJobBusy
        service, state, contact = self.make_service()
        state["bills"] = [{
            "id": "yesterday", "role": "customer",
            "contact_id": contact["id"], "date": "2026-12-22",
            "items": [], "display": "客户甲",
            "source_message_ids": ["0:9:9"]}]
        started, release = threading.Event(), threading.Event()
        service._analyze_contact = (
            lambda *a, **k: (started.set(), release.wait(timeout=10),
                             {"found": 0})[2])
        first = service.bookkeeping_analyze({"contact_id": contact["id"]})
        self.assertTrue(started.wait(timeout=5))
        with self.assertRaises(BkJobBusy):
            service.bookkeeping_supplement(
                {"id": "yesterday", "text": "这张是香港的"})
        release.set()
        self.wait_job(service, first["job_id"])

    def test_startup_recovers_stuck_recognizing(self):
        # Program closed mid-recognition: persisted 识别中 must come
        # back as 未识别 with the reason, not stick forever.
        service, state, contact = self.make_service()
        contact["recognition_status"] = "recognizing"
        service._recover_interrupted_recognition()
        self.assertEqual(contact["recognition_status"], "unrecognized")
        self.assertIn("中断", contact["recognition_error"])
        from pathlib import Path
        source = Path("core/service.py").read_text(encoding="utf-8")
        init = source[source.index("def _initialize"):]
        self.assertIn("self._recover_interrupted_recognition()",
                      init[:init.index("def appearance")])

    def test_analyze_all_sync_pins_day_and_targets(self):
        # Contacts added / date switched after prepare cleared must
        # not change what the batch recognises.
        service, state, contact = self.make_service()
        seen = []

        def fake_analyze(payload, auto_review=True, pre_cleared=False,
                         prepared=False):
            seen.append(payload)
            return {"found": 0, "bills_recorded": 0, "problems": 0,
                    "images_sent": 0, "images_unavailable": 0}

        service._analyze_contact = fake_analyze
        service.bookkeeping_ai_pair = lambda payload: {}
        service.bookkeeping_ai_review_mismatches = (
            lambda payload: {"review_result": {}})
        bk.add_contact(state, "customer", "s9", "新来的", "scope")
        result = service._bookkeeping_analyze_all_sync(
            {"day": "2026-12-20", "contact_ids": [contact["id"]]},
            pre_cleared=True)
        self.assertEqual([p["contact_id"] for p in seen], [contact["id"]])
        self.assertEqual(seen[0]["day"], "2026-12-20")
        self.assertEqual(len(result["results"]), 1)

    def test_run_parse_all_typeerror_inside_does_not_rerun(self):
        from core import scheduler
        calls = []

        class Fake:
            def sync_sessions(self, manual=True):
                return {}

            def _bookkeeping_analyze_all_sync(self, payload,
                                              pre_cleared=False):
                calls.append((payload, pre_cleared))
                raise TypeError("内部bug")

        with self.assertRaises(TypeError):
            scheduler.run_parse_all(
                Fake(), pre_cleared=True, day="2026-12-23",
                contact_ids=["c1"])
        self.assertEqual(calls, [({"full": False, "day": "2026-12-23",
                                   "contact_ids": ["c1"]}, True)])


class UncertainIssuePreservationTest(unittest.TestCase):
    def test_agreement_keeps_second_pass_issue(self):
        # Two models agree on items but the second pass raised its
        # own 待核对: it must stay visible, not settle silently.
        state = bk.normalize_state(None)
        settings = bk.normalize_settings(
            {"api_key": "k1", "model": "m1",
             "model_2": "m2", "api_key_2": "k2"})
        item = {"product": "12", "amount": 35, "region": "mo",
                "uncertain": True, "reason": "看不清",
                "source_message_id": "0:1:1"}
        queues = {
            "m1": [([item], [])],
            "m2": [([dict(item, uncertain=False, reason="")],
                    [{"label": "13号", "reason": "还有一笔看不清",
                      "source_message_id": "0:1:1"}])]}

        def opener(request, timeout=None):
            body = json.loads(request.data.decode())
            items, issues = queues[body["model"]][0]
            return ai_opener(items, issues)(request, timeout)

        datas, info = bk.analyze_messages(
            "customer", "张三", [msg(1, "", kind="image")], settings,
            image_urls={"0:1:1": "data:image/jpeg;base64,x"},
            opener=opener, products=state["products"])
        self.assertEqual(len(datas[0]["issues"]), 1)
        self.assertIn("还有一笔看不清",
                      json.dumps(datas[0]["issues"], ensure_ascii=False))
        self.assertEqual(info["uncertain_resolved_message_ids"], [])
