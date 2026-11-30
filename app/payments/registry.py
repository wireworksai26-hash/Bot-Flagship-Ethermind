from __future__ import annotations

from app.config import Settings
from app.payments.base import PaymentProvider
from app.payments.midtrans import MidtransQrisProvider
from app.payments.qris_static import StaticQrisProvider
from app.payments.signed import SignedWebhookProvider
from app.payments.stars import RefundFn, StarsProvider


def build_providers(settings: Settings, *, stars_refund: RefundFn | None = None) -> dict[str, PaymentProvider]:
    secret = settings.payment_hmac_secret.get_secret_value()
    providers: dict[str, PaymentProvider] = {}
    for name in settings.provider_names:
        if name in ("mock", "qris"):
            providers[name] = SignedWebhookProvider(name, secret, settings.payment_tolerance_seconds)
        elif name == "qris_static":
            providers[name] = StaticQrisProvider(settings.qris_static_payload)
        elif name == "midtrans":
            providers[name] = MidtransQrisProvider(
                settings.midtrans_server_key.get_secret_value(),
                settings.midtrans_base_url,
                acquirer=settings.midtrans_acquirer,
            )
        elif name == "stars":
            providers[name] = StarsProvider(stars_refund)
    return providers


def default_provider_for(providers: dict[str, PaymentProvider], currency: str) -> PaymentProvider | None:
    for p in providers.values():
        if currency in p.currencies:
            return p
    return None
