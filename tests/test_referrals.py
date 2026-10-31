from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.referrals.analytics import percentage_rate
from app.referrals.attribution import is_self_referral, parse_referral_start_parameter
from app.referrals.content import validate_campaign_copy
from app.referrals.eligibility import payment_ineligibility_reason
from app.referrals.fraud_detection import classify_referral_risk
from app.referrals.models import ReferralCampaignDraft, VerifiedPaymentEvent
from app.referrals.payout_crypto import decrypt_payout_details, encrypt_payout_details, mask_payout_details
from app.referrals.reward_engine import calculate_reward, round_currency
from app.config import Settings
from app.referrals.service import ReferralService


def _campaign(**overrides):
    value = {
        "name": "Student referral offer",
        "description": "Invite a new student to learn about our service.",
        "objective": "Acquire eligible first-time customers.",
        "reward_type": "FIXED",
        "reward_amount": "100.00",
        "currency": "ETB",
        "currency_minor_units": 2,
        "minimum_qualifying_amount": "250.00",
        "maximum_reward_per_order": "100.00",
        "minimum_withdrawal_amount": "200.00",
        "budget_limit": "5000.00",
        "eligible_services": ["research_support"],
        "target_audience": "University students",
        "campaign_start_at": datetime.now(timezone.utc) - timedelta(hours=1),
        "campaign_end_at": datetime.now(timezone.utc) + timedelta(days=30),
        "terms": "One reward after a verified qualifying first purchase.",
    }
    value.update(overrides)
    return value


def _payment(**overrides):
    value = {
        "payment_id": "pay-001",
        "order_id": "order-001",
        "customer_id": "customer-001",
        "customer_telegram_user_id": 222,
        "amount_received": "1000.00",
        "currency": "ETB",
        "payment_status": "VERIFIED",
        "refund_status": "NOT_REFUNDED",
        "verified_at": datetime.now(timezone.utc),
        "service_key": "research_support",
        "is_first_time_customer": True,
    }
    value.update(overrides)
    return VerifiedPaymentEvent.model_validate(value)


def test_campaign_model_accepts_only_fixed_or_percentage_money_rules():
    fixed = ReferralCampaignDraft.model_validate(_campaign())
    assert fixed.reward_amount == Decimal("100.00")
    with pytest.raises(ValidationError):
        ReferralCampaignDraft.model_validate(_campaign(reward_amount="-1"))
    with pytest.raises(ValidationError):
        ReferralCampaignDraft.model_validate(_campaign(reward_type="PERCENTAGE", reward_amount=None, reward_percentage="0"))
    with pytest.raises(ValidationError):
        ReferralCampaignDraft.model_validate(_campaign(reward_percentage="5"))
    percent = ReferralCampaignDraft.model_validate(_campaign(reward_type="PERCENTAGE", reward_amount=None, reward_percentage="10"))
    assert percent.reward_percentage == Decimal("10")


def test_campaign_dates_require_timezones_and_end_after_start():
    with pytest.raises(ValidationError):
        ReferralCampaignDraft.model_validate(_campaign(campaign_start_at="2026-10-14T10:00:00"))
    with pytest.raises(ValidationError):
        ReferralCampaignDraft.model_validate(_campaign(campaign_end_at=datetime.now(timezone.utc) - timedelta(days=1)))
    with pytest.raises(ValidationError, match="ETB amounts must use two"):
        ReferralCampaignDraft.model_validate(_campaign(currency_minor_units=3))


def test_fixed_and_percentage_reward_calculations_use_decimal_caps_and_currency_rounding():
    assert calculate_reward(_campaign(), Decimal("1000.00")) == Decimal("100.00")
    percentage = _campaign(
        reward_type="PERCENTAGE", reward_amount=None, reward_percentage="10",
        maximum_reward_per_order="150.00", currency_minor_units=2,
    )
    assert calculate_reward(percentage, Decimal("1000.00")) == Decimal("100.00")
    assert calculate_reward(percentage, Decimal("2500.00")) == Decimal("150.00")
    assert round_currency(Decimal("1.005"), 2) == Decimal("1.01")
    with pytest.raises(ValueError, match="budget"):
        calculate_reward(_campaign(), Decimal("500.00"), budget_remaining=Decimal("50.00"))


def test_reward_caps_apply_to_customer_and_referrer_lifetimes():
    campaign = _campaign(maximum_reward_per_customer="180.00", maximum_reward_per_referrer="250.00")
    assert calculate_reward(campaign, Decimal("1000"), customer_rewards=Decimal("150")) == Decimal("30.00")
    assert calculate_reward(campaign, Decimal("1000"), referrer_rewards=Decimal("220")) == Decimal("30.00")
    with pytest.raises(ValueError, match="cap"):
        calculate_reward(campaign, Decimal("1000"), customer_rewards=Decimal("180"))


def test_referral_start_parser_rejects_malformed_or_non_referral_payloads():
    assert parse_referral_start_parameter("ref_a8K92xBcD111") == "A8K92XBCD111"
    assert parse_referral_start_parameter("post_abc") is None
    assert parse_referral_start_parameter("ref_123") is None
    assert parse_referral_start_parameter("ref_hello-world") is None
    assert is_self_referral(12, 12)
    assert not is_self_referral(12, 13)


def test_payment_eligibility_uses_verified_amount_currency_service_and_first_time_flag():
    campaign = _campaign()
    event = _payment()
    assert payment_ineligibility_reason(event, campaign, event.verified_at - timedelta(days=2)) is None
    with pytest.raises(ValidationError):
        _payment(payment_status="PENDING")
    assert payment_ineligibility_reason(_payment(currency="USD"), campaign, event.verified_at) == "currency_mismatch"
    assert payment_ineligibility_reason(_payment(service_key="unlisted"), campaign, event.verified_at) == "service_not_eligible"
    assert payment_ineligibility_reason(_payment(is_first_time_customer=False), campaign, event.verified_at) == "existing_customer"
    assert payment_ineligibility_reason(_payment(amount_received="10"), campaign, event.verified_at) == "below_minimum"


def test_payout_details_are_encrypted_and_masked_and_reject_secrets():
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    encrypted = encrypt_payout_details("Mobile Money | +251911123456", key)
    assert "+251911123456" not in encrypted
    assert decrypt_payout_details(encrypted, key) == "Mobile Money | +251911123456"
    assert mask_payout_details("+251911123456") == "••••3456"
    with pytest.raises(ValueError, match="PIN"):
        encrypt_payout_details("Mobile wallet PIN 1234", key)
    with pytest.raises(ValueError, match="REFERRAL_PAYOUT_ENCRYPTION_KEY"):
        encrypt_payout_details("mobile money 123456", None)


def test_campaign_copy_flags_wrong_money_percent_and_iso_dates():
    campaign = _campaign()
    start = campaign["campaign_start_at"].isoformat()
    end = campaign["campaign_end_at"].isoformat()
    assert validate_campaign_copy({"body": f"Earn 100 ETB between {start[:10]} and {end[:10]}"}, campaign) == []
    errors = validate_campaign_copy({"body": "Earn 250 ETB and get 20% commission by 2026-01-01."}, campaign)
    assert len(errors) >= 2
    capped = _campaign(maximum_reward_per_customer="180.00", maximum_reward_per_referrer="250.00")
    assert validate_campaign_copy({"body": "Lifetime cap: 180 ETB per customer and 250 ETB per referrer."}, capped) == []


def test_risk_rules_flag_only_deterministic_self_referral_and_high_velocity():
    assert classify_referral_risk(self_referral=True, referrals_in_last_24_hours=0) == ("SELF_REFERRAL", "HIGH")
    assert classify_referral_risk(self_referral=False, referrals_in_last_24_hours=11) == ("HIGH_REFERRAL_VELOCITY", "MEDIUM")
    assert classify_referral_risk(self_referral=False, referrals_in_last_24_hours=10) is None
    assert classify_referral_risk(self_referral=False, referrals_in_last_24_hours=100, enabled=False) is None


def test_analytics_rates_return_unavailable_for_zero_denominator():
    assert percentage_rate(1, 4) == Decimal("25.00")
    assert percentage_rate(0, 0) is None


@pytest.mark.asyncio
async def test_payment_event_requires_verified_backend_data_and_uses_transactional_rpc():
    class Database:
        def __init__(self):
            self.calls = []

        async def rpc(self, name, args):
            self.calls.append((name, args))
            return SimpleNamespace(data={"outcome": "NO_ATTRIBUTION"})

    db = Database()
    service = ReferralService(db, Settings(max_referral_reward_percentage=35))
    result = await service.on_qualifying_payment_verified(_payment())
    assert result["outcome"] == "NO_ATTRIBUTION"
    name, args = db.calls[0]
    assert name == "process_verified_referral_payment"
    assert args["p_payment"]["payment_status"] == "VERIFIED"
    assert Decimal(args["p_max_reward_percentage"]) == Decimal("35")
    assert args["p_risk_review_enabled"] is True

    draft = ReferralCampaignDraft.model_validate(_campaign(
        reward_type="PERCENTAGE", reward_amount=None, reward_percentage="40",
    ))
    with pytest.raises(ValueError, match="configured 35%"):
        await service.create_campaign(draft, 1, uuid4())


@pytest.mark.asyncio
async def test_qualifying_payment_notifies_participant_and_admin_after_commit():
    class Database:
        async def rpc(self, name, args):
            assert name == "process_verified_referral_payment"
            return SimpleNamespace(data={
                "outcome": "PENDING_APPROVAL", "reward_id": str(uuid4()),
                "referrer_telegram_user_id": 17, "reward_amount": "100.00", "currency": "ETB",
            })

    messages = []

    async def notify(user_id, message):
        messages.append((user_id, message))

    service = ReferralService(Database(), Settings(telegram_admin_ids="42", _env_file=None))
    service.notification_sender = notify
    result = await service.on_qualifying_payment_verified(_payment())

    assert result["outcome"] == "PENDING_APPROVAL"
    assert [user_id for user_id, _ in messages] == [17, 42]
    assert "awaiting administrator approval" in messages[0][1]
    assert "awaiting administrator approval" in messages[1][1]


def test_phase_two_migration_uses_atomic_budget_and_append_only_ledger_contracts():
    sql = (Path(__file__).parents[1] / "migrations" / "002_referral_campaigns.sql").read_text(encoding="utf-8").lower()
    assert "for update" in sql
    assert "qualifying_payment_id text not null unique" in sql
    assert "referral_rewards_one_reward_per_order_idx" in sql
    assert "reward_ledger_is_append_only" in sql
    assert "maximum_reward_per_customer',c.maximum_reward_per_customer" in sql
    assert sql.count("if exists(select 1 from referral_refund_events where refund_id=p_refund_id)") >= 2
    assert "greatest(0,r.qualifying_amount-coalesce(f.refunded_amount,0))" in sql
    assert "on conflict (campaign_id) where event_type='budget_threshold_80' do nothing" in sql
    assert "create table if not exists public.orders" not in sql
    assert "create table if not exists public.payments" not in sql
    assert "drop table" not in sql
    assert "truncate table" not in sql
