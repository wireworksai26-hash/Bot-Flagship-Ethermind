from __future__ import annotations

from typing import Any


class AppError(Exception):
    code = "internal_error"
    status = 500
    user_message = "Terjadi kesalahan di sistem kami. Coba lagi sebentar lagi."

    def __init__(self, message: str | None = None, *, details: Any = None, code: str | None = None):
        super().__init__(message or self.user_message)
        self.message = message or self.user_message
        self.details = details
        if code:
            self.code = code

    def as_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            body["details"] = self.details
        return {"error": body}


class ValidationFailed(AppError):
    code = "validation_error"
    status = 422
    user_message = "Data yang dikirim belum valid."


class NotFoundError(AppError):
    code = "not_found"
    status = 404
    user_message = "Data tidak ditemukan."


class ConflictError(AppError):
    code = "conflict"
    status = 409
    user_message = "Permintaan bentrok dengan kondisi saat ini."


class OutOfStock(ConflictError):
    code = "out_of_stock"
    user_message = "Stok produk tidak cukup."


class InvalidTransition(ConflictError):
    code = "invalid_transition"
    user_message = "Perubahan status tidak diizinkan."


class Unauthorized(AppError):
    code = "unauthorized"
    status = 401
    user_message = "Autentikasi diperlukan."


class Forbidden(AppError):
    code = "forbidden"
    status = 403
    user_message = "Anda tidak punya izin untuk ini."


class RateLimited(AppError):
    code = "rate_limited"
    status = 429
    user_message = "Terlalu banyak permintaan. Tunggu sebentar."


class NotConfigured(AppError):
    code = "not_configured"
    status = 503
    user_message = "Fitur ini belum dikonfigurasi."


class PaymentError(AppError):
    code = "payment_error"
    status = 400
    user_message = "Pembayaran tidak dapat diproses."


class BadSignature(PaymentError):
    code = "bad_signature"
    status = 400
    user_message = "Tanda tangan tidak valid."


class DeliveryBlocked(Exception):
    """Pengguna memblokir bot atau chat tidak lagi ada."""


class DeliveryTransient(Exception):
    """Kegagalan sementara saat mengirim; boleh dicoba lagi."""
