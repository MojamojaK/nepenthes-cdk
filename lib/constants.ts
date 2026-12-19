function requireEnv(name: string): string {
    const value = process.env[name];
    if (!value) {
        throw new Error(`Missing required environment variable: ${name}`);
    }
    return value;
}

// Secrets (loaded from .env locally, from environment variables in CI)
export const PUSHOVER_API_KEY = requireEnv("PUSHOVER_API_KEY");
export const PAGEE_USER_KEY = requireEnv("PAGEE_USER_KEY");
export const EMAIL_ADDRESS = requireEnv("EMAIL_ADDRESS");
export const SB_TOKEN = requireEnv("SB_TOKEN");
export const SB_SECRET_KEY = requireEnv("SB_SECRET_KEY");

// Metric constants (not secrets)
export const METRIC_NAMESPACE = "NHomeZero";
export const METRIC_NAME_HEARTBEAT = "Heartbeat";

// Pushover makes no sound from QUIET_START_HOUR until QUIET_END_HOUR the next morning (Japan time, whole hours)
export const QUIET_START_HOUR = 23;
export const QUIET_END_HOUR = 10;
