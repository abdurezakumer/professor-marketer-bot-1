from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.config import Settings
from app.database.client import SupabaseDatabase, result_one, result_rows
from app.wallet.verification import DirectReceiptVerifier, ReceiptVerification

CBE_REQUIRED_RECEIVER_NAME = "Abedurazak Umer Imam"
RECEIPT_MAX_AGE_HOURS = 72


class SystemCoinWalletService:
    """System coin balances, receipt verification, and reviewed top-ups."""

    def __init__(self, db: SupabaseDatabase, config: Settings) -> None:
        self.db = db
        self.config = config
        self.verifier = DirectReceiptVerifier(config)

    def _require_enabled(self) -> None:
        if self.config.demo_mode:
            raise ValueError("System coin top-ups are disabled in this free personal demo.")

    async def balance(self, telegram_user_id: int) -> Decimal:
        row = result_one(await self.db.execute(
            self.db.client.table("system_coin_wallets").select("balance")
            .eq("telegram_user_id", telegram_user_id).limit(1)
        ))
        return Decimal(str((row or {}).get("balance") or 0))

    async def requests_for_user(self, telegram_user_id: int, limit: int = 5) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(
            self.db.client.table("system_coin_topup_requests")
            .select("id,amount,status,review_note,created_at,decided_at,payment_provider,payment_verification_status,payment_amount_etb,payment_transaction_at,payment_payer_name")
            .eq("telegram_user_id", telegram_user_id)
            .order("created_at", desc=True).limit(max(1, min(limit, 20)))
        ))

    async def ledger_for_user(self, telegram_user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(
            self.db.client.table("system_coin_ledger")
            .select("amount,balance_after,entry_type,note,created_at")
            .eq("telegram_user_id", telegram_user_id)
            .order("created_at", desc=True).limit(max(1, min(limit, 20)))
        ))

    async def create_topup_request(
        self,
        telegram_user_id: int,
        coin_amount: Decimal,
        provider: str,
        transaction_id: str,
        payment_details: str,
        receipt_file_id: str | None,
        receipt_fingerprint: str | None,
        idempotency_key: UUID,
    ) -> dict[str, Any]:
        self._require_enabled()
        result = await self.db.rpc("submit_system_coin_topup_receipt", {
            "p_telegram_user_id": telegram_user_id,
            "p_amount": str(coin_amount),
            "p_provider": provider,
            "p_transaction_id": transaction_id,
            "p_payment_details": payment_details[:500],
            "p_receipt_file_id": receipt_file_id,
            "p_receipt_fingerprint": receipt_fingerprint,
            "p_idempotency_key": str(idempotency_key),
        })
        data = getattr(result, "data", None)
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, str):
            data = {"id": data}
        if not isinstance(data, dict):
            raise RuntimeError("The database did not return a top-up request result.")
        data.setdefault("amount", str(coin_amount))
        return data

    async def verify_topup(
        self,
        request: dict[str, Any],
        provider: str,
        transaction_id: str,
        submitted_text: str = "",
    ) -> tuple[dict[str, Any], ReceiptVerification]:
        self._require_enabled()
        verification = await self.verifier.verify(provider, transaction_id, submitted_text)
        rate = self.config.system_coin_topup_rate
        amount_expected = (
            (Decimal(str(request["amount"])) * rate).quantize(Decimal("0.01"))
            if rate is not None else None
        )
        auto_credit = False
        if verification.verified and verification.status != "EXPIRED":
            expected_receiver_name = self.verifier._normalize_name(CBE_REQUIRED_RECEIVER_NAME)
            actual_receiver_name = self.verifier._normalize_name(verification.receiver_name or "")
            expected_account = "".join(ch for ch in self.config.system_coin_topup_receiver_account if ch.isdigit())
            actual_account = "".join(ch for ch in (verification.receiver_account or "") if ch.isdigit())
            account_matches = not (
                expected_account and actual_account and len(expected_account) >= 8 and len(actual_account) >= 8
                and not (actual_account == expected_account or actual_account.endswith(expected_account)
                         or expected_account.endswith(actual_account))
            )
            receiver_matches = bool(actual_receiver_name == expected_receiver_name and account_matches)
            received_amount_matches = bool(
                amount_expected is not None and verification.amount_etb is not None
                and verification.amount_etb >= amount_expected
            )
            now = datetime.now(timezone.utc)
            received_at = verification.transaction_at
            recent = bool(
                received_at and received_at.tzinfo
                and now - timedelta(hours=RECEIPT_MAX_AGE_HOURS) <= received_at.astimezone(timezone.utc) <= now
            )
            has_payer = bool(verification.payer_name)
            if received_at and not recent:
                verification = ReceiptVerification(
                    "EXPIRED", "This receipt is outside the 72-hour payment window.", verified=True,
                    provider=verification.provider, amount_etb=verification.amount_etb,
                    currency=verification.currency, transaction_at=verification.transaction_at,
                    payer_name=verification.payer_name, receiver_name=verification.receiver_name,
                    receiver_account=verification.receiver_account,
                    verification_method=verification.verification_method,
                )
            auto_credit = bool(
                verification.status == "VERIFIED" and rate is not None
                and receiver_matches and received_amount_matches and recent and has_payer
                and verification.currency == "ETB"
            )
            if not auto_credit and verification.status != "EXPIRED":
                messages = []
                if verification.status == "MANUAL_REVIEW" and verification.message:
                    messages.append(verification.message)
                if rate is None:
                    messages.append("system coin ETB price is not configured")
                if not receiver_matches:
                    messages.append("the receiving account/name could not be matched")
                if not received_amount_matches:
                    messages.append("the bank amount is below the selected package price")
                if not recent:
                    messages.append("the bank timestamp is missing or outside the 72-hour window")
                if not has_payer:
                    messages.append("the bank did not return a payer name")
                if verification.currency != "ETB":
                    messages.append("the bank currency is not ETB")
                if messages:
                    verification = ReceiptVerification(
                        "MANUAL_REVIEW", "; ".join(messages) or "The receipt needs admin review.",
                        verified=True, provider=verification.provider, amount_etb=verification.amount_etb,
                        currency=verification.currency, transaction_at=verification.transaction_at,
                        payer_name=verification.payer_name, receiver_name=verification.receiver_name,
                        receiver_account=verification.receiver_account,
                        verification_method=verification.verification_method,
                    )

        result = result_one(await self.db.rpc("record_system_coin_topup_verification", {
            "p_request_id": request["id"],
            "p_provider": provider,
            "p_transaction_id": transaction_id,
            "p_verification_status": verification.status,
            "p_verified": verification.verified,
            "p_auto_credit": auto_credit,
            "p_amount_etb": str(verification.amount_etb) if verification.amount_etb is not None else None,
            "p_currency": verification.currency,
            "p_transaction_at": verification.transaction_at.isoformat() if verification.transaction_at else None,
            "p_payer_name": verification.payer_name,
            "p_receiver_name": verification.receiver_name,
            "p_receiver_account": verification.receiver_account,
            "p_verification_method": verification.verification_method,
            "p_verification_details": verification.message[:500],
            "p_expected_amount_etb": str(amount_expected) if amount_expected is not None else None,
            "p_max_age_hours": RECEIPT_MAX_AGE_HOURS,
        }))
        if not result:
            raise RuntimeError("The database did not return the verification result.")
        return result, verification

    async def pending_requests(self, limit: int = 20) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(
            self.db.client.table("system_coin_topup_requests")
            .select("id,telegram_user_id,amount,payment_details,status,created_at,payment_provider,payment_transaction_id,payment_receipt_file_id,payment_verification_status,payment_verification_details,payment_amount_etb,payment_expected_amount_etb,payment_currency,payment_transaction_at,payment_payer_name,payment_receiver_name,payment_receiver_account")
            .eq("status", "PENDING")
            .order("created_at", desc=False).limit(max(1, min(limit, 50)))
        ))

    async def topup_request(self, request_id: UUID) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("system_coin_topup_requests")
            .select("id,telegram_user_id,amount,payment_details,status,review_note,created_at,payment_provider,payment_transaction_id,payment_receipt_file_id,payment_verification_status,payment_verification_details,payment_amount_etb,payment_expected_amount_etb,payment_currency,payment_transaction_at,payment_payer_name,payment_receiver_name,payment_receiver_account,payment_verification_method")
            .eq("id", str(request_id)).limit(1)
        ))

    async def decide_topup(
        self,
        request_id: UUID,
        admin_telegram_user_id: int,
        decision: str,
        review_note: str | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        result = result_one(await self.db.rpc("decide_system_coin_topup", {
            "p_request_id": str(request_id),
            "p_admin_telegram_user_id": admin_telegram_user_id,
            "p_decision": decision,
            "p_review_note": review_note,
        }))
        if not result:
            raise RuntimeError("The database did not return the top-up decision.")
        return result
