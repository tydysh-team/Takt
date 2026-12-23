BEGIN;
UPDATE users SET auth_version = auth_version + 1;
DELETE FROM refresh_sessions;
DELETE FROM admin_sessions;
DELETE FROM mfa_challenges;
UPDATE account_action_tokens SET revoked_at = CURRENT_TIMESTAMP
WHERE used_at IS NULL AND revoked_at IS NULL;
UPDATE user_totp SET pending_secret = NULL, pending_expires_at = NULL
WHERE pending_secret IS NOT NULL OR pending_expires_at IS NOT NULL;
COMMIT;
