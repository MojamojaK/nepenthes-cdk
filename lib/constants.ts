// Secrets live in SSM Parameter Store (us-west-2), created by hand in the console: never in this repo, the
// CloudFormation template or a function's configuration. The Lambdas get only these names and read the values
// when they run (lambda/secrets_store.py). The alarm email is a plain String parameter, resolved at deploy.
export const PARAM_SB_TOKEN = "/nepenthes/switchbot/token";            // SecureString
export const PARAM_SB_SECRET_KEY = "/nepenthes/switchbot/secret";      // SecureString
export const PARAM_PUSHOVER_API_KEY = "/nepenthes/pushover/app-token"; // SecureString
export const PARAM_PAGEE_USER_KEY = "/nepenthes/pushover/user-key";    // SecureString
export const PARAM_ALARM_EMAIL = "/nepenthes/alarm-email";             // String

// Metric constants (not secrets)
export const METRIC_NAMESPACE = "NHomeZero";
export const METRIC_NAME_HEARTBEAT = "Heartbeat";
// 1 when the Pi's control loop has run for a while and can switch its plugs, even if a plug or every meter is missing
export const METRIC_NAME_LOOP_ALIVE = "LoopAlive";

// Pushover makes no sound from QUIET_START_HOUR until QUIET_END_HOUR the next morning (Japan time, whole hours)
export const QUIET_START_HOUR = 23;
export const QUIET_END_HOUR = 11;

// The permissions boundary every role in the stack must have; managed in aws-infra
export const ROLE_BOUNDARY_POLICY = "NepenthesStackBoundary";

// Switched off by AWS when the Pi has been silent long enough to page: what it last switched on stays on while it is
// gone. The pump, fans and fogger are left alone.
export const SAFE_OFF_PLUGS = ["N. Peltier Upper", "N. Peltier Lower", "N. UV", "N. Heater"];
