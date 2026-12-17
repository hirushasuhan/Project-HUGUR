//! Tier policy module (VS2)
//! Direct, pure translation of Python `_calculate_budget`.

#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};

pub const COMPRESSED_AVAIL_MB: f64 = 512.0;
pub const COMPRESSED_LOAD_PCT: f64 = 90.0;
pub const BALANCED_AVAIL_MB: f64 = 2048.0;
pub const BALANCED_LOAD_PCT: f64 = 75.0;
pub const LOW_BATTERY_PCT: f64 = 20.0;
pub const HOT_CPU_LOAD_PCT: f64 = 90.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ComputeTier {
    HIGH,
    BALANCED,
    COMPRESSED,
}

impl ComputeTier {
    pub fn downgrade(self) -> Self {
        match self {
            ComputeTier::HIGH => ComputeTier::BALANCED,
            ComputeTier::BALANCED => ComputeTier::COMPRESSED,
            ComputeTier::COMPRESSED => ComputeTier::COMPRESSED,
        }
    }
}

fn deserialize_opt_f64_or_special<'de, D>(deserializer: D) -> Result<Option<f64>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    match serde_json::Value::deserialize(deserializer)? {
        serde_json::Value::Null => Ok(None),
        serde_json::Value::Number(n) => n
            .as_f64()
            .map(Some)
            .ok_or_else(|| serde::de::Error::custom(format!("invalid f64 number: {}", n))),
        serde_json::Value::String(s) => match s.as_str() {
            "nan" => Ok(Some(f64::NAN)),
            "inf" => Ok(Some(f64::INFINITY)),
            "-inf" => Ok(Some(f64::NEG_INFINITY)),
            other => Err(serde::de::Error::custom(format!(
                "unsupported float literal string: {}",
                other
            ))),
        },
        other => Err(serde::de::Error::custom(format!(
            "expected null, number, or special float string, got {}",
            other
        ))),
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BatteryInfo {
    #[serde(default, deserialize_with = "deserialize_opt_f64_or_special")]
    pub percent: Option<f64>,
    pub on_ac: Option<bool>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HardwareBudget {
    pub allow_speculation: bool,
    pub compute_tier: ComputeTier,
    pub max_context_bytes: u64,
    pub reasons: Vec<String>,
    pub thread_pool_limit: usize,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TierInput {
    #[serde(default, deserialize_with = "deserialize_opt_f64_or_special")]
    pub avail_ram_mb: Option<f64>,
    #[serde(default, deserialize_with = "deserialize_opt_f64_or_special")]
    pub memory_load_pct: Option<f64>,
    #[serde(default, deserialize_with = "deserialize_opt_f64_or_special")]
    pub cpu_load_pct: Option<f64>,
    pub battery: Option<BatteryInfo>,
    pub cpu_cores: usize,
}

pub fn calculate_budget(
    avail_ram_mb: Option<f64>,
    memory_load_pct: Option<f64>,
    cpu_load_pct: Option<f64>,
    battery: Option<BatteryInfo>,
    cpu_cores: usize,
) -> HardwareBudget {
    let mut reasons = Vec::new();

    let mut tier = match (avail_ram_mb, memory_load_pct) {
        (Some(avail), Some(load)) if avail.is_finite() && load.is_finite() => {
            if avail < COMPRESSED_AVAIL_MB || load >= COMPRESSED_LOAD_PCT {
                reasons.push("critical-memory".to_string());
                ComputeTier::COMPRESSED
            } else if avail < BALANCED_AVAIL_MB || load >= BALANCED_LOAD_PCT {
                reasons.push("memory-pressure".to_string());
                ComputeTier::BALANCED
            } else {
                ComputeTier::HIGH
            }
        }
        _ => {
            reasons.push("memory-telemetry-unavailable".to_string());
            ComputeTier::BALANCED
        }
    };

    let mut speculation_ok = true;
    let on_low_battery = match battery {
        Some(ref b) => {
            b.on_ac == Some(false)
                && b.percent
                    .filter(|v| v.is_finite())
                    .is_some_and(|p| p < LOW_BATTERY_PCT)
        }
        None => false,
    };
    if on_low_battery {
        tier = tier.downgrade();
        speculation_ok = false;
        reasons.push("low-battery".to_string());
    }

    let cpu_hot = cpu_load_pct
        .filter(|v| v.is_finite())
        .is_some_and(|load| load >= HOT_CPU_LOAD_PCT);
    if cpu_hot {
        speculation_ok = false;
        reasons.push("cpu-saturated".to_string());
    }

    let effective_cores = cpu_cores.max(1);
    let mut threads = match tier {
        ComputeTier::COMPRESSED => 1,
        ComputeTier::BALANCED => std::cmp::min(2, effective_cores),
        ComputeTier::HIGH => effective_cores,
    };
    if cpu_hot {
        threads = std::cmp::max(1, threads / 2);
    }

    let max_context_bytes = match tier {
        ComputeTier::HIGH => 64 * 1024 * 1024,
        ComputeTier::BALANCED => 16 * 1024 * 1024,
        ComputeTier::COMPRESSED => 2 * 1024 * 1024,
    };

    let allow_speculation = tier == ComputeTier::HIGH && speculation_ok;

    HardwareBudget {
        allow_speculation,
        compute_tier: tier,
        max_context_bytes,
        reasons,
        thread_pool_limit: threads,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_null_inputs_fallback_to_balanced() {
        let budget = calculate_budget(None, None, None, None, 4);
        assert_eq!(budget.compute_tier, ComputeTier::BALANCED);
        assert_eq!(budget.reasons, vec!["memory-telemetry-unavailable"]);
        assert_eq!(budget.max_context_bytes, 16 * 1024 * 1024);
        assert!(!budget.allow_speculation);
        assert_eq!(budget.thread_pool_limit, 2);
    }

    #[test]
    fn test_boundaries() {
        // 511.9 -> COMPRESSED, 512.0 -> BALANCED (at low load)
        let b1 = calculate_budget(Some(511.9), Some(10.0), None, None, 8);
        assert_eq!(b1.compute_tier, ComputeTier::COMPRESSED);

        let b2 = calculate_budget(Some(512.0), Some(10.0), None, None, 8);
        assert_eq!(b2.compute_tier, ComputeTier::BALANCED);

        // 2047.9 -> BALANCED, 2048.0 -> HIGH
        let b3 = calculate_budget(Some(2047.9), Some(10.0), None, None, 8);
        assert_eq!(b3.compute_tier, ComputeTier::BALANCED);

        let b4 = calculate_budget(Some(2048.0), Some(10.0), None, None, 8);
        assert_eq!(b4.compute_tier, ComputeTier::HIGH);
    }

    #[test]
    fn test_battery_downgrade() {
        let bat = Some(BatteryInfo {
            percent: Some(15.0),
            on_ac: Some(false),
        });
        let b = calculate_budget(Some(8000.0), Some(10.0), None, bat, 8);
        assert_eq!(b.compute_tier, ComputeTier::BALANCED);
        assert_eq!(b.reasons, vec!["low-battery"]);
        assert!(!b.allow_speculation);
    }

    #[test]
    fn test_non_finite_memory_telemetry_falls_back_to_balanced() {
        let non_finite_values = [f64::NAN, f64::INFINITY, f64::NEG_INFINITY];

        for bad in non_finite_values {
            let b_avail = calculate_budget(Some(bad), Some(10.0), None, None, 8);
            assert_eq!(b_avail.compute_tier, ComputeTier::BALANCED);
            assert_eq!(b_avail.reasons, vec!["memory-telemetry-unavailable"]);
            assert_eq!(b_avail.max_context_bytes, 16 * 1024 * 1024);
            assert!(!b_avail.allow_speculation);
            assert_eq!(b_avail.thread_pool_limit, 2);

            let b_load = calculate_budget(Some(8000.0), Some(bad), None, None, 8);
            assert_eq!(b_load.compute_tier, ComputeTier::BALANCED);
            assert_eq!(b_load.reasons, vec!["memory-telemetry-unavailable"]);
            assert_eq!(b_load.max_context_bytes, 16 * 1024 * 1024);
            assert!(!b_load.allow_speculation);
            assert_eq!(b_load.thread_pool_limit, 2);

            let b_both = calculate_budget(Some(bad), Some(bad), None, None, 8);
            assert_eq!(b_both.compute_tier, ComputeTier::BALANCED);
            assert_eq!(b_both.reasons, vec!["memory-telemetry-unavailable"]);
            assert_eq!(b_both.max_context_bytes, 16 * 1024 * 1024);
            assert!(!b_both.allow_speculation);
            assert_eq!(b_both.thread_pool_limit, 2);
        }
    }

    #[test]
    fn test_non_finite_battery_and_cpu_telemetry_ignored() {
        let non_finite_values = [f64::NAN, f64::INFINITY, f64::NEG_INFINITY];

        for bad in non_finite_values {
            let bat = Some(BatteryInfo {
                percent: Some(bad),
                on_ac: Some(false),
            });
            let b = calculate_budget(Some(8000.0), Some(10.0), Some(bad), bat, 8);
            assert_eq!(b.compute_tier, ComputeTier::HIGH);
            assert!(b.reasons.is_empty());
            assert!(b.allow_speculation);
            assert_eq!(b.thread_pool_limit, 8);
        }
    }

    #[test]
    fn test_zero_cpu_cores_clamped_to_at_least_one_thread() {
        let high = calculate_budget(Some(8000.0), Some(10.0), None, None, 0);
        assert_eq!(high.compute_tier, ComputeTier::HIGH);
        assert_eq!(high.thread_pool_limit, 1);

        let balanced = calculate_budget(Some(1024.0), Some(10.0), None, None, 0);
        assert_eq!(balanced.compute_tier, ComputeTier::BALANCED);
        assert_eq!(balanced.thread_pool_limit, 1);

        let compressed = calculate_budget(Some(256.0), Some(10.0), None, None, 0);
        assert_eq!(compressed.compute_tier, ComputeTier::COMPRESSED);
        assert_eq!(compressed.thread_pool_limit, 1);

        let hot_high = calculate_budget(Some(8000.0), Some(10.0), Some(95.0), None, 0);
        assert_eq!(hot_high.compute_tier, ComputeTier::HIGH);
        assert_eq!(hot_high.thread_pool_limit, 1);
        assert_eq!(hot_high.reasons, vec!["cpu-saturated"]);
        assert!(!hot_high.allow_speculation);
    }

    #[test]
    fn test_tier_input_deserializes_special_float_strings() {
        let raw = r#"{
            "avail_ram_mb": "nan",
            "memory_load_pct": "inf",
            "cpu_load_pct": "-inf",
            "battery": {"percent": "nan", "on_ac": false},
            "cpu_cores": 0
        }"#;
        let input: TierInput = serde_json::from_str(raw).expect("valid special float strings");
        assert!(input.avail_ram_mb.is_some_and(|v| v.is_nan()));
        assert_eq!(input.memory_load_pct, Some(f64::INFINITY));
        assert_eq!(input.cpu_load_pct, Some(f64::NEG_INFINITY));
        assert!(input
            .battery
            .as_ref()
            .and_then(|b| b.percent)
            .is_some_and(|v| v.is_nan()));

        let invalid = r#"{"avail_ram_mb": "not-a-float", "memory_load_pct": 10.0, "cpu_load_pct": null, "battery": null, "cpu_cores": 4}"#;
        assert!(serde_json::from_str::<TierInput>(invalid).is_err());
    }
}
