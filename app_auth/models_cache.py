import secrets

from django.conf import settings
from django.core.cache import cache

from app_auth.models import User


class OTPCache:
    """One-time code in the cache: constant-time compare and a wrong-guess limit.

    After settings.OTP_MAX_ATTEMPTS wrong guesses the code is deleted, so even
    the right code stops working and the user has to request a new one.
    """

    def __init__(self, token_key: str) -> None:
        self.token_key = token_key
        self.attempts_key = f"{token_key}:attempts"

    def setToken(self, token_value, expire_time=300):
        cache.set(self.token_key, token_value, timeout=expire_time)
        cache.set(self.attempts_key, 0, timeout=expire_time)

    def getTokenValue(self):
        return cache.get(self.token_key)

    def validateToken(self, token):
        stored_token = self.getTokenValue()
        if stored_token is None or token is None:
            return False
        if secrets.compare_digest(str(stored_token).encode(), str(token).encode()):
            return True
        if self._addFailedAttempt() >= settings.OTP_MAX_ATTEMPTS:
            self.deleteCache()
        return False

    def _addFailedAttempt(self):
        try:
            return cache.incr(self.attempts_key)
        except ValueError:  # counter expired or was never set
            cache.set(self.attempts_key, 1, timeout=300)
            return 1

    def deleteCache(self):
        cache.delete_many([self.token_key, self.attempts_key])


class PasswordResetCache(OTPCache):
    def __init__(self, email: str) -> None:
        super().__init__(f"password_reset:{email}")


class UserMFAInfoCache(OTPCache):
    def __init__(self, user: User) -> None:
        super().__init__(f"user_mfa_token_{user.id}")
        self.user_key = f"user_mfa_{user.id}"

    def needMFA(self):
        # currently just checking if user was authenticated with OTP in the last 24 hours
        if self.getUserValue() is None:
            return True
        return False

    def getUserValue(self):
        return cache.get(self.user_key)

    def setUserValue(
        self, value="for the moment random value", expire_time=60 * 60 * 24
    ):
        cache.set(self.user_key, value, timeout=expire_time)

    def deleteTokenCache(self):
        self.deleteCache()
