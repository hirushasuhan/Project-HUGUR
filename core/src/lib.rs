//! Personal Agentic AI - Core Library (Phase 2 VS2 & VS3)
//! Stateless, hardware-aware reasoning engine foundations.

#![deny(unsafe_code)]

pub mod bridge;
pub mod cli;
pub mod conformance;
pub mod ed25519;
pub mod ingest;
pub(crate) mod sha256;
#[cfg(test)]
pub(crate) mod test_prng;
pub mod tier;
pub mod updater;
pub mod url_policy;
pub mod verify_loop;
pub mod win32;
