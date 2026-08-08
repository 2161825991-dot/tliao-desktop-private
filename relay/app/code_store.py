import hashlib
import logging
import secrets
import threading
import time

from redis import Redis

from .errors import RelayError
from .security import hmac_value

logger = logging.getLogger("tliao.relay.email")


class VerificationCodeStore:
    def issue(self, email, ttl):
        raise NotImplementedError

    def consume(self, email, code):
        raise NotImplementedError


class MemoryVerificationCodeStore(VerificationCodeStore):
    def __init__(self, pepper):
        self.pepper = pepper
        self.values = {}
        self.rate = {}
        self.attempts = {}
        self.lock = threading.Lock()

    def issue(self, email, ttl):
        code = f"{secrets.randbelow(1_000_000):06d}"
        with self.lock:
            now = time.time()
            recent = [value for value in self.rate.get(email, []) if value > now - 3600]
            if recent and recent[-1] > now - 60:
                raise RelayError(429, "verification_rate_limited", "Please wait before requesting another code")
            if len(recent) >= 5:
                raise RelayError(429, "verification_rate_limited", "Too many verification codes were requested")
            recent.append(now)
            self.rate[email] = recent
            self.values[email] = (hmac_value(self.pepper, email + "\0" + code), time.time() + ttl)
            self.attempts[email] = 0
        return code

    def consume(self, email, code):
        with self.lock:
            value = self.values.get(email)
            if not value or value[1] < time.time():
                self.values.pop(email, None)
                return False
            attempts = self.attempts.get(email, 0) + 1
            self.attempts[email] = attempts
            if attempts > 5:
                self.values.pop(email, None)
                raise RelayError(429, "verification_attempts_exceeded", "Too many verification attempts")
        valid = bool(
            value
            and value[1] >= time.time()
            and secrets.compare_digest(
                value[0], hmac_value(self.pepper, email + "\0" + code)
            )
        )
        if valid:
            with self.lock:
                self.values.pop(email, None)
                self.attempts.pop(email, None)
        return valid


class RedisVerificationCodeStore(VerificationCodeStore):
    def __init__(self, url, pepper):
        self.redis = Redis.from_url(url, decode_responses=True)
        self.pepper = pepper

    def issue(self, email, ttl):
        digest_email = hashlib.sha256(email.encode()).hexdigest()
        cooldown_key = "email-code-cooldown:" + digest_email
        count_key = "email-code-hour:" + digest_email
        if not self.redis.set(cooldown_key, "1", nx=True, ex=60):
            raise RelayError(429, "verification_rate_limited", "Please wait before requesting another code")
        count = self.redis.incr(count_key)
        if count == 1:
            self.redis.expire(count_key, 3600)
        if count > 5:
            raise RelayError(429, "verification_rate_limited", "Too many verification codes were requested")
        code = f"{secrets.randbelow(1_000_000):06d}"
        digest = hmac_value(self.pepper, email + "\0" + code)
        self.redis.setex("email-code:" + digest_email, ttl, digest)
        self.redis.delete("email-code-attempts:" + digest_email)
        return code

    def consume(self, email, code):
        digest_email = hashlib.sha256(email.encode()).hexdigest()
        key = "email-code:" + digest_email
        attempts_key = "email-code-attempts:" + digest_email
        attempts = self.redis.incr(attempts_key)
        if attempts == 1:
            self.redis.expire(attempts_key, 600)
        if attempts > 5:
            self.redis.delete(key)
            raise RelayError(429, "verification_attempts_exceeded", "Too many verification attempts")
        expected = self.redis.get(key)
        actual = hmac_value(self.pepper, email + "\0" + code)
        valid = bool(expected and secrets.compare_digest(expected, actual))
        if valid:
            self.redis.delete(key, attempts_key)
        return valid


class DevelopmentEmailProvider:
    def deliver(self, email, code):
        email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()[:12]
        # The test-only HTTP response may expose a code when explicitly enabled,
        # but logs must remain safe to upload in diagnostics.
        logger.info("development verification code issued recipient_hash=%s", email_hash)


class UnavailableEmailProvider:
    def deliver(self, _email, _code):
        raise RelayError(
            503,
            "email_provider_unavailable",
            "Email delivery is not configured",
        )
