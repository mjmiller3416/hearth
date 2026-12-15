"""The parser and the grouping, on synthetic emails shaped like the real senders'."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import unittest

from helpers import at, message

import shipping

UPS_NO = "1Z999AA10123456784"
USPS_NO = "9400111899223333444455"
FEDEX_NO = "123456789012"
NOW = at("2026-12-14 12:00")


def sha16(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def notices(msg: dict, exclude: set[str] | None = None) -> list[dict]:
    return shipping.notices_from_message(msg, exclude or set())


def one(msg: dict) -> dict:
    found = notices(msg)
    assert len(found) == 1, f"expected one notice, got {found}"
    return found[0]


def packages(*msgs: dict, now: dt.datetime = NOW, show_store: bool = False, days: int = 21) -> list[dict]:
    found = [n for m in msgs for n in notices(m)]
    return shipping.build_packages(found, now, days=days, show_store=show_store)


UPS = "UPS <mcinfo@ups.com>"
USPS = "USPS <auto-reply@usps.com>"
FEDEX = "FedEx <TrackingUpdates@fedex.com>"
AMAZON = '"Amazon.com" <shipment-tracking@amazon.com>'


class Ups(unittest.TestCase):
    def test_scheduled_tomorrow(self) -> None:
        n = one(message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}\nShip To: somewhere", sender=UPS))
        self.assertEqual((n["status"], n["carrier"], n["expected"]), ("shipped", "ups", "2026-12-15"))
        self.assertEqual(n["tracking"], [sha16(UPS_NO)])

    def test_delivered_merges_with_scheduled(self) -> None:
        pkgs = packages(
            message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}", sender=UPS, when="2026-12-13 08:00"),
            message("Your UPS Package was delivered", f"Tracking Number: {UPS_NO}\nDelivered On: Monday, 12/14/2026 10:12 AM", sender=UPS, when="2026-12-14 10:15"),
        )
        self.assertEqual(len(pkgs), 1)
        p = pkgs[0]
        self.assertEqual((p["id"], p["carrier"], p["status"], p["expected"]), (sha16(UPS_NO), "ups", "delivered", None))
        self.assertEqual(p["delivered_at"], "2026-12-14T15:15:00Z")

    def test_spaced_tracking_number(self) -> None:
        n = one(message("UPS Update: Package Scheduled for Delivery Tuesday", "Tracking Number: 1Z 999 AA1 01 2345 6784", sender=UPS))
        self.assertEqual(n["tracking"], [sha16(UPS_NO)])
        self.assertEqual(n["expected"], "2026-12-15")

    def test_attempted_is_delayed(self) -> None:
        self.assertEqual(one(message("UPS Update: Delivery Attempted", f"Tracking Number: {UPS_NO}", sender=UPS))["status"], "delayed")

    def test_ups_marketing_is_not_a_package(self) -> None:
        self.assertEqual(notices(message("Save 20% on your next UPS Store visit", "Come in for holiday deals.", sender=UPS)), [])


class Usps(unittest.TestCase):
    def test_expected_delivery_subject(self) -> None:
        n = one(message("USPS® Expected Delivery on Wednesday, December 16, 2026 arriving by 9:00pm 9400 1118 9922 3333 4444 55", "Your item is on its way.", sender=USPS))
        self.assertEqual((n["status"], n["carrier"], n["expected"]), ("shipped", "usps", "2026-12-16"))
        self.assertEqual(n["tracking"], [sha16(USPS_NO)])

    def test_weekday_in_subject_disagreeing_with_date_takes_the_date(self) -> None:
        n = one(message("USPS® Expected Delivery on Monday, December 16, 2026 arriving by 9:00pm " + USPS_NO, sender=USPS))
        self.assertEqual(n["expected"], "2026-12-16")

    def test_item_delivered_merges(self) -> None:
        pkgs = packages(
            message("USPS® Expected Delivery on Wednesday, December 16, 2026 arriving by 9:00pm 9400 1118 9922 3333 4444 55", sender=USPS, when="2026-12-13 07:00"),
            message(f"USPS® Item Delivered, In/At Mailbox {USPS_NO}", "Your item was delivered in or at the mailbox at 11:02 am on December 14, 2026.", sender=USPS, when="2026-12-14 11:05"),
        )
        self.assertEqual([(p["status"], p["carrier"]) for p in pkgs], [("delivered", "usps")])

    def test_out_for_delivery_expected_today(self) -> None:
        pkgs = packages(message(f"USPS® Item Out for Delivery {USPS_NO}", "Your item is out for delivery.", sender=USPS, when="2026-12-14 07:30"))
        self.assertEqual([(p["status"], p["expected"]) for p in pkgs], [("out_for_delivery", "2026-12-14")])

    def test_impb_with_zip_prefix(self) -> None:
        n = one(message("USPS® Item Out for Delivery", f"Tracking: 42012345{USPS_NO}", sender=USPS))
        self.assertEqual(n["tracking"], [sha16(USPS_NO)])

    def test_digest_count_without_numbers(self) -> None:
        digest = message(
            "Your Daily Digest for Mon, 12/14 is ready to view",
            "COMING TO YOUR MAILBOX SOON\nYou have 2 packages expected for delivery today.\nMAIL (3)",
            sender="USPS Informed Delivery <USPSInformeddelivery@email.informeddelivery.usps.com>",
            when="2026-12-14 06:00",
        )
        pkgs = packages(digest)
        self.assertEqual([(p["carrier"], p["status"], p["expected"]) for p in pkgs], [("usps", "shipped", "2026-12-14")] * 2)
        self.assertEqual(len({p["id"] for p in pkgs}), 2)

    def test_digest_count_minus_known_usps_packages(self) -> None:
        digest = message(
            "Your Daily Digest for Mon, 12/14 is ready to view",
            "You have 2 packages expected for delivery today.",
            sender="USPS Informed Delivery <USPSInformeddelivery@email.informeddelivery.usps.com>",
            when="2026-12-14 06:00",
        )
        tracked = message(f"USPS® Item Out for Delivery {USPS_NO}", sender=USPS, when="2026-12-14 07:30")
        pkgs = packages(digest, tracked)
        self.assertEqual(len(pkgs), 2)

    def test_digest_with_numbers(self) -> None:
        digest = message(
            "Your Daily Digest for Mon, 12/14 is ready to view",
            f"PACKAGES (1)\nExpected Delivery Today\nTracking Number: {USPS_NO}",
            sender="USPS Informed Delivery <USPSInformeddelivery@email.informeddelivery.usps.com>",
            when="2026-12-14 06:00",
        )
        pkgs = packages(digest)
        self.assertEqual([(p["id"], p["expected"]) for p in pkgs], [(sha16(USPS_NO), "2026-12-14")])


class Fedex(unittest.TestCase):
    def test_scheduled_weekday(self) -> None:
        n = one(message("Your package is scheduled for delivery Tuesday", f"Tracking ID {FEDEX_NO}\nShip date: Fri 12/11/2026", sender=FEDEX, when="2026-12-13 10:00"))
        self.assertEqual((n["status"], n["carrier"], n["expected"]), ("shipped", "fedex", "2026-12-15"))
        self.assertEqual(n["tracking"], [sha16(FEDEX_NO)])

    def test_delivered_merges(self) -> None:
        pkgs = packages(
            message("Your package is scheduled for delivery Tuesday", f"Tracking ID {FEDEX_NO}", sender=FEDEX, when="2026-12-13 10:00"),
            message(f"Delivered: Your FedEx package {FEDEX_NO}", "Your package was delivered Mon 12/14/2026 at 1:02pm.", sender=FEDEX, when="2026-12-14 13:05"),
        )
        self.assertEqual([(p["status"], p["id"]) for p in pkgs], [("delivered", sha16(FEDEX_NO))])

    def test_exception_is_delayed(self) -> None:
        n = one(message("FedEx Shipment 123456789012: Delivery exception", "A delivery exception has occurred. New estimated delivery: Thursday, December 17", sender=FEDEX))
        self.assertEqual((n["status"], n["expected"]), ("delayed", "2026-12-17"))

    def test_tracking_from_link(self) -> None:
        html = f'<p>Your package is on its way.</p><a href="https://www.fedex.com/fedextrack/?trknbr={FEDEX_NO}">Track</a>'
        n = one(message("Your package is on its way", sender=FEDEX, html=html))
        self.assertEqual(n["tracking"], [sha16(FEDEX_NO)])


class Amazon(unittest.TestCase):
    ORDER = "111-1234567-1234567"

    def ordered(self, when: str = "2026-12-12 20:00") -> dict:
        return message(
            'Ordered: "Wooden Train Set for Toddlers..." and 1 more item',
            f"Thanks for your order, M.\nArriving Thursday\nShip to: M\nOrder # {self.ORDER}\nOrder Total: $42.17",
            sender='"Amazon.com" <auto-confirm@amazon.com>',
            when=when,
        )

    def test_ordered(self) -> None:
        n = one(self.ordered())
        self.assertEqual((n["status"], n["carrier"], n["expected"]), ("ordered", "amazon", "2026-12-17"))
        self.assertEqual(n["order"], sha16("amazon:" + self.ORDER))

    def test_order_to_delivered_is_one_package(self) -> None:
        shipped = message('Shipped: "Wooden Train Set for Toddlers..."', f"Your package is on the way.\nArriving Wednesday\nOrder # {self.ORDER}", sender=AMAZON, when="2026-12-14 08:00")
        ofd = message('Out for delivery: "Wooden Train Set for Toddlers..."', f"Arriving today\nOrder # {self.ORDER}", sender=AMAZON, when="2026-12-16 07:00")
        delivered = message('Delivered: "Wooden Train Set for Toddlers..."', f"Your package was left near the front door.\nOrder # {self.ORDER}", sender=AMAZON, when="2026-12-16 14:00")
        now = at("2026-12-16 15:00")
        self.assertEqual([p["status"] for p in packages(self.ordered(), now=now)], ["ordered"])
        p = packages(self.ordered(), shipped, now=now)[0]
        self.assertEqual((p["status"], p["expected"], p["carrier"]), ("shipped", "2026-12-16", "amazon"))
        p = packages(self.ordered(), shipped, ofd, now=now)[0]
        self.assertEqual((p["status"], p["expected"]), ("out_for_delivery", "2026-12-16"))
        pkgs = packages(self.ordered(), shipped, ofd, delivered, now=now)
        self.assertEqual([(p["status"], p["id"]) for p in pkgs], [("delivered", sha16("amazon:" + self.ORDER))])

    def test_item_name_does_not_decide_status(self) -> None:
        n = one(message('Shipped: "Delivered Fresh Coffee Mug, Out For Delivery Edition"', f"Arriving tomorrow\nOrder # {self.ORDER}", sender=AMAZON))
        self.assertEqual((n["status"], n["expected"]), ("shipped", "2026-12-15"))

    def test_arriving_prefix(self) -> None:
        n = one(message('Arriving tomorrow: "Socks"', f"Order # {self.ORDER}\nTrack package", sender=AMAZON))
        self.assertEqual((n["status"], n["expected"]), ("shipped", "2026-12-15"))

    def test_running_late(self) -> None:
        n = one(message("Your package is running late", f"Now arriving Friday, December 18\nOrder # {self.ORDER}", sender=AMAZON))
        self.assertEqual((n["status"], n["expected"]), ("delayed", "2026-12-18"))

    def test_store_name_only_when_asked(self) -> None:
        self.assertIsNone(packages(self.ordered())[0]["store"])
        self.assertEqual(packages(self.ordered(), show_store=True)[0]["store"], "Amazon")

    def test_digital_order_is_not_a_package(self) -> None:
        msg = message("Amazon.com order of The Long Book.", f"Thanks for your order. Order # {self.ORDER}. Read it now on Kindle.", sender="Amazon.com <digital-no-reply@amazon.com>")
        self.assertEqual(notices(msg), [])

    def test_tba_tracking(self) -> None:
        n = one(message('Shipped: "Socks"', f"Tracking ID: TBA123456789012\nOrder # {self.ORDER}", sender=AMAZON))
        self.assertEqual((n["tracking"], n["carrier"]), ([sha16("TBA123456789012")], "amazon"))


class Stores(unittest.TestCase):
    def test_shopify_shipment_merges_with_ups(self) -> None:
        store = message(
            "A shipment from order #1234 is on the way",
            f"Your order is on the way. Track your shipment to see the delivery status.\nUPS tracking number: {UPS_NO}",
            sender="Cozy Socks Co <store@cozysocks.com>",
            when="2026-12-12 15:00",
        )
        ups = message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}", sender=UPS, when="2026-12-13 08:00")
        pkgs = packages(store, ups, show_store=True)
        self.assertEqual(len(pkgs), 1)
        p = pkgs[0]
        self.assertEqual((p["carrier"], p["status"], p["expected"], p["store"]), ("ups", "shipped", "2026-12-14", "Cozy Socks Co"))

    def test_on_its_way_with_range(self) -> None:
        n = one(message("Your order is on its way", "Order #A10234\nEstimated delivery: Dec 16 - Dec 18\nTrack your package", sender="Maple & Pine <shipping@mapleandpine.com>"))
        self.assertEqual((n["status"], n["expected"], n["expected_end"]), ("shipped", "2026-12-16", "2026-12-18"))

    def test_en_dash_range_same_month(self) -> None:
        n = one(message("Your order is on its way", "Order #A10234. Arriving Dec 16–18. Track your package.", sender="Maple & Pine <shipping@mapleandpine.com>"))
        self.assertEqual((n["expected"], n["expected_end"]), ("2026-12-16", "2026-12-18"))

    def test_narvar_delivered(self) -> None:
        n = one(message("Your order has been delivered", "Order number: 9876543. Your package was delivered.", sender="Kids Outfitter <kidsoutfitter@ecomm.narvar.com>"))
        self.assertEqual(n["status"], "delivered")

    def test_update_subject_reads_body(self) -> None:
        n = one(message("Shipping update for order #1234", "Good news! Your order is out for delivery today.", sender="Cozy Socks Co <store@cozysocks.com>"))
        self.assertEqual((n["status"], n["expected"]), ("out_for_delivery", "2026-12-14"))

    def test_update_subject_without_clear_body_is_left_out(self) -> None:
        msg = message("Order update #1234", "We'll email you again when it's delivered. Thanks for shopping.", sender="Cozy Socks Co <store@cozysocks.com>")
        self.assertEqual(notices(msg), [])

    def test_target_shipped(self) -> None:
        n = one(message("Your Target order has shipped", "Order #912001234567\nShipped via FedEx\nArrives by Wed, Dec 16", sender="Target <orders@oe.target.com>"))
        self.assertEqual((n["status"], n["carrier"], n["expected"]), ("shipped", "fedex", "2026-12-16"))

    def test_walmart_shipped(self) -> None:
        n = one(message("Shipped: 2 items from order #2000123-45678901", "Arrives Dec 17\nTrack package", sender="Walmart.com <help@walmart.com>"))
        self.assertEqual((n["status"], n["expected"]), ("shipped", "2026-12-17"))

    def test_walmart_arrived(self) -> None:
        self.assertEqual(one(message("Arrived: your items from order #2000123-45678901", "Your package was delivered.", sender="Walmart.com <help@walmart.com>"))["status"], "delivered")

    def test_etsy_shipped_with_store_name(self) -> None:
        msg = message("Your Etsy Purchase from WoodToysShop has shipped", "Tracking: 9400 1118 9922 3333 4444 55\nEstimated delivery: Dec 17-19\nOrder #3123456789", sender="Etsy Transactions <transaction@etsy.com>")
        n = one(msg)
        self.assertEqual((n["status"], n["carrier"], n["store"]), ("shipped", "usps", "Etsy"))
        self.assertEqual((n["expected"], n["expected_end"]), ("2026-12-17", "2026-12-19"))

    def test_best_buy(self) -> None:
        n = one(message("Your order has shipped", "Order Number: BBY01-806123456789\nEstimated Delivery: Tue, Dec 15\nCarrier: UPS", sender="Best Buy Notifications <BestBuyInfo@emailinfo.bestbuy.com>"))
        self.assertEqual((n["status"], n["carrier"], n["expected"], n["store"]), ("shipped", "ups", "2026-12-15", "Best Buy"))

    def test_ordered_needs_shipping_intent(self) -> None:
        good = message("Thanks for your order!", "Order #A10234\nShipping address: 1 Main St\nWe'll let you know when it ships.", sender="Maple & Pine <orders@mapleandpine.com>")
        self.assertEqual(one(good)["status"], "ordered")
        receipt = message("Thank you for your purchase", "Order #A10234\nYour download is ready.", sender="Some App <receipts@someapp.com>")
        self.assertEqual(notices(receipt), [])

    def test_html_only_body(self) -> None:
        html = "<html><head><style>p{}</style></head><body><p>Your order is on its way!</p><table><tr><td>Estimated arrival:</td><td>Thursday, December 17</td></tr></table><a href='https://www.ups.com/track?tracknum=1Z999AA10123456784'>Track</a></body></html>"
        n = one(message("Your order is on its way", sender="Cozy Socks Co <store@cozysocks.com>", html=html))
        self.assertEqual((n["expected"], n["carrier"], n["tracking"]), ("2026-12-17", "ups", [sha16(UPS_NO)]))

    def test_multi_shipment_order_does_not_merge_unrelated_trackings(self) -> None:
        a = message("A shipment from order #1234 is on the way", f"UPS tracking: {UPS_NO}", sender="Cozy Socks Co <store@cozysocks.com>")
        b = message("A shipment from order #1234 is on the way", f"USPS tracking: {USPS_NO}", sender="Cozy Socks Co <store@cozysocks.com>")
        delivered = message("Your order has been delivered", "Order #1234. Your package was delivered.", sender="Cozy Socks Co <store@cozysocks.com>", when="2026-12-14 11:00")
        pkgs = packages(a, b, delivered)
        self.assertEqual(sorted(p["status"] for p in pkgs), ["shipped", "shipped"])


class LeftOut(unittest.TestCase):
    def test_promotions_label(self) -> None:
        self.assertEqual(notices(message("Your order has shipped", "Track your package", labels=("INBOX", "CATEGORY_PROMOTIONS"))), [])

    def test_excluded_address_in_to(self) -> None:
        msg = message("Your order has shipped", f"Tracking {UPS_NO}", to="Business <owner@business.example>")
        self.assertEqual(notices(msg, {"owner@business.example"}), [])
        self.assertEqual(len(notices(msg, {"other@business.example"})), 1)

    def test_excluded_address_in_delivered_to_and_cc(self) -> None:
        for header in ("Delivered-To", "Cc", "X-Forwarded-To"):
            msg = message("Your order has shipped", f"Tracking {UPS_NO}", headers={header: "owner@business.example"})
            self.assertEqual(notices(msg, {"owner@business.example"}), [], header)

    def test_person_writing_about_a_package(self) -> None:
        self.assertEqual(notices(message("It shipped!", f"Tracking {UPS_NO}, should be there Tuesday", sender="Aunt May <may@gmail.com>")), [])

    def test_carrier_impersonation(self) -> None:
        self.assertEqual(notices(message("Your package could not be delivered", "Update your address", sender="USPS <alerts@usps-redelivery.example>")), [])

    def test_failed_dmarc(self) -> None:
        msg = message("Your order has shipped", f"Tracking {UPS_NO}", headers={"Authentication-Results": "mx.google.com; dkim=fail; spf=softfail; dmarc=fail"})
        self.assertEqual(notices(msg), [])
        msg = message("Your order has shipped", f"Tracking {UPS_NO}", headers={"Authentication-Results": "mx.google.com; dkim=pass header.i=@cozysocks.com; spf=pass; dmarc=pass"})
        self.assertEqual(len(notices(msg)), 1)

    def test_food_delivery(self) -> None:
        self.assertEqual(notices(message("Your order is on its way", "Your Dasher is heading to you", sender="DoorDash <no-reply@doordash.com>")), [])

    def test_returns(self) -> None:
        self.assertEqual(notices(message("Your return has been delivered", f"Tracking {UPS_NO}")), [])

    def test_sale_mentioning_shipping(self) -> None:
        self.assertEqual(notices(message("Holiday sale: 30% off + free shipping", "Shop now")), [])

    def test_pickup(self) -> None:
        self.assertEqual(notices(message("Your order is ready for pickup", "Order #A10234", sender="Best Buy <BestBuyInfo@emailinfo.bestbuy.com>")), [])

    def test_store_shipped_without_any_evidence(self) -> None:
        self.assertEqual(notices(message("Your order shipped", "Thanks!")), [])

    def test_marketing_in_updates_without_an_order(self) -> None:
        msg = message("Shipped free: get it by Christmas", "Order now and get it by Dec 24. Delivered to your door.")
        self.assertEqual(notices(msg), [])

    def test_will_be_delivered_is_not_delivered(self) -> None:
        n = one(message("Your package will be delivered today", f"Tracking {UPS_NO}"))
        self.assertEqual((n["status"], n["expected"]), ("shipped", "2026-12-14"))

    def test_sent_mail(self) -> None:
        self.assertEqual(notices(message("Your order has shipped", f"Tracking {UPS_NO}", labels=("SENT",))), [])

    def test_broken_message_does_not_raise(self) -> None:
        self.assertEqual(shipping.notices_from_message({"id": "x", "payload": {"parts": [{"mimeType": "text/plain", "body": {"data": "!!!"}}]}}, set()), [])
        self.assertEqual(shipping.notices_from_message({}, set()), [])


class Filters(unittest.TestCase):
    def test_delivered_more_than_a_day_ago(self) -> None:
        msg = message("Your UPS Package was delivered", f"Tracking Number: {UPS_NO}", sender=UPS, when="2026-12-13 10:00")
        self.assertEqual(len(packages(msg, now=at("2026-12-14 09:59"))), 1)
        self.assertEqual(packages(msg, now=at("2026-12-14 10:01")), [])

    def test_only_ordered_for_more_than_ten_days(self) -> None:
        msg = Amazon().ordered(when="2026-12-01 10:00")
        self.assertEqual(len(packages(msg, now=at("2026-12-04 10:00"))), 1)
        self.assertEqual(packages(msg, now=at("2026-12-12 10:00")), [])

    def test_expected_long_past_without_delivery(self) -> None:
        msg = message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}", sender=UPS, when="2026-12-07 08:00")
        self.assertEqual(len(packages(msg, now=at("2026-12-10 12:00"))), 1)
        self.assertEqual(packages(msg, now=at("2026-12-11 12:00")), [])

    def test_no_activity_in_days(self) -> None:
        msg = message("Your order is on its way", f"Tracking {UPS_NO}", when="2026-11-20 08:00")
        self.assertEqual(len(packages(msg, now=at("2026-12-04 08:00"), days=21)), 1)
        self.assertEqual(packages(msg, now=at("2026-12-14 08:00"), days=21), [])

    def test_at_most_twenty_newest_first(self) -> None:
        msgs = [message("Your order is on its way", f"Order #{1000 + i}\nTrack your package", when=f"2026-12-14 {i % 24:02d}:{i // 24:02d}") for i in range(25)]
        pkgs = packages(*msgs, now=at("2026-12-15 00:00"))
        self.assertEqual(len(pkgs), 20)
        self.assertEqual(pkgs[0]["id"], sha16("cozysocks.com:1023"))

    def test_nothing_private_in_the_summary(self) -> None:
        msgs = [
            message('Shipped: "Secret Lego Castle Gift"', "Order # 111-1234567-1234567\nArriving Wednesday\nShip to: 1 Hidden Lane", sender=AMAZON),
            message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}\nShip To: 1 Hidden Lane", sender=UPS),
        ]
        blob = json.dumps(packages(*msgs, show_store=True))
        for secret in ("Lego", "Castle", "Hidden", UPS_NO, "111-1234567-1234567", "1234567", "mcinfo", "shipment-tracking"):
            self.assertNotIn(secret, blob)
        for p in json.loads(blob):
            self.assertEqual(set(p), {"id", "carrier", "status", "expected", "expected_end", "delivered_at", "store"})
            self.assertIn(p["carrier"], shipping.CARRIERS)
            self.assertIn(p["status"], shipping.STATUSES)


class Dates(unittest.TestCase):
    def expected(self, body: str, when: str) -> tuple[str | None, str | None]:
        n = one(message("Your order is on its way", body + "\nOrder #A10234\nTrack your package", when=when))
        return n["expected"], n["expected_end"]

    def test_tomorrow_is_the_household_day(self) -> None:
        # 10:30 pm Monday in New York is already Tuesday in UTC: tomorrow is still Tuesday.
        self.assertEqual(self.expected("Arriving tomorrow", "2026-12-14 22:30"), ("2026-12-15", None))

    def test_weekday_same_day_is_today(self) -> None:
        self.assertEqual(self.expected("Arriving Monday", "2026-12-14 08:00"), ("2026-12-14", None))

    def test_weekday_over_new_year(self) -> None:
        self.assertEqual(self.expected("Arriving Friday", "2026-12-30 08:00"), ("2027-01-01", None))

    def test_month_day_into_january(self) -> None:
        self.assertEqual(self.expected("Arriving Jan 2", "2026-12-30 08:00"), ("2027-01-02", None))

    def test_numeric_into_january(self) -> None:
        self.assertEqual(self.expected("Estimated delivery date: 1/4", "2026-12-30 08:00"), ("2027-01-04", None))

    def test_range_over_new_year(self) -> None:
        self.assertEqual(self.expected("Estimated delivery: Dec 30 - Jan 3", "2026-12-28 08:00"), ("2026-12-30", "2027-01-03"))

    def test_bare_day_range_over_month_end(self) -> None:
        self.assertEqual(self.expected("Arriving Dec 30–2", "2026-12-28 08:00"), ("2026-12-30", "2027-01-02"))

    def test_december_named_in_january(self) -> None:
        self.assertEqual(self.expected("Estimated delivery: Dec 31 - Jan 4", "2027-01-02 08:00"), ("2026-12-31", "2027-01-04"))

    def test_explicit_year(self) -> None:
        self.assertEqual(self.expected("Expected delivery on Monday, January 4, 2027", "2026-12-30 08:00"), ("2027-01-04", None))

    def test_numeric_with_year(self) -> None:
        self.assertEqual(self.expected("Scheduled delivery: 12/16/2026", "2026-12-14 08:00"), ("2026-12-16", None))

    def test_between_and(self) -> None:
        self.assertEqual(self.expected("Your package should arrive between Wednesday, Dec 16 and Friday, Dec 18", "2026-12-14 08:00"), ("2026-12-16", "2026-12-18"))

    def test_time_before_the_date(self) -> None:
        self.assertEqual(self.expected("Arriving by 9:00 pm Tuesday", "2026-12-14 08:00"), ("2026-12-15", None))

    def test_ordinal(self) -> None:
        self.assertEqual(self.expected("Estimated arrival: December 17th", "2026-12-14 08:00"), ("2026-12-17", None))

    def test_day_month_order(self) -> None:
        self.assertEqual(self.expected("Estimated arrival: 17 December", "2026-12-14 08:00"), ("2026-12-17", None))

    def test_no_date(self) -> None:
        self.assertEqual(self.expected("Arriving soon, by 9:00pm", "2026-12-14 08:00"), (None, None))

    def test_far_dates_are_ignored(self) -> None:
        self.assertEqual(self.expected("Expected delivery: 6/30/2027", "2026-12-14 08:00"), (None, None))

    def test_words_that_look_like_days_are_not(self) -> None:
        self.assertEqual(self.expected("Arriving satisfied customers say", "2026-12-14 08:00"), (None, None))
        self.assertEqual(self.expected("Delivery may change due to weather", "2026-12-14 08:00"), (None, None))

    def test_no_feb_30(self) -> None:
        self.assertEqual(self.expected("Arriving Feb 30", "2026-12-14 08:00"), (None, None))


class Store(unittest.TestCase):
    def name(self, sender: str) -> str | None:
        return shipping.store_name(shipping.read_mail(message("x", sender=sender)))

    def test_names(self) -> None:
        self.assertEqual(self.name('"Amazon.com" <shipment-tracking@amazon.com>'), "Amazon")
        self.assertEqual(self.name("Target <orders@oe.target.com>"), "Target")
        self.assertEqual(self.name("Walmart.com <help@walmart.com>"), "Walmart")
        self.assertEqual(self.name("Etsy Transactions <transaction@etsy.com>"), "Etsy")
        self.assertEqual(self.name("Best Buy Notifications <x@emailinfo.bestbuy.com>"), "Best Buy")
        self.assertEqual(self.name("Cozy Socks Co Shipping Updates <store@cozysocks.com>"), "Cozy Socks Co")
        self.assertEqual(self.name("Order Updates <orders@kohls.com>"), "Kohls")
        self.assertIsNone(self.name("Order Updates <x@ecomm.narvar.com>"))
        self.assertLessEqual(len(self.name("A Very Long Store Name That Keeps Going And Going Forever <x@long.com>") or ""), 40)


if __name__ == "__main__":
    unittest.main()
