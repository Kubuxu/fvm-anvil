// Copyright 2026 Kubuxu
// SPDX-License-Identifier: MIT OR Apache-2.0

//! Versioned ForestCAR checkpoints of live node state.

use std::fs::File;

use anyhow::{Context, Result, ensure};
use cid::Cid;
use fvm_ipld_blockstore::Blockstore;
use fvm_ipld_encoding::{DAG_CBOR, tuple::*};
use multihash_codetable::{Code, MultihashDigest};

use crate::forest_car::{ForestCar, ForestCarWriter};
use crate::traversal::traverse_blockstore;

const FORMAT_NAME: &str = "fvm-anvil-checkpoint";
const FORMAT_VERSION: u64 = 1;

/// The committed state and execution context needed to resume a node.
#[derive(Clone, Debug, Eq, PartialEq, Deserialize_tuple, Serialize_tuple)]
pub struct CheckpointMetadata {
    pub state_root: Cid,
    pub bundle_root: Cid,
    pub network_version: u32,
    pub chain_id: u64,
    pub block_gas_limit: u64,
    pub epoch: i64,
    pub timestamp: u64,
    #[serde(with = "base_fee_bytes")]
    pub base_fee_per_gas: u128,
    pub accounts: Vec<[u8; 20]>,
}

/// Reads checkpoint metadata from an archive with metadata and state roots, in that order.
/// Other root layouts (including the single root of a Press archive) return `None`.
pub fn read_checkpoint(archive: &ForestCar) -> Result<Option<CheckpointMetadata>> {
    let [metadata_root, state_root] = archive.roots() else {
        return Ok(None);
    };
    ensure!(metadata_root.codec() == DAG_CBOR, "checkpoint metadata root must be DAG-CBOR");
    let block = archive
        .get(metadata_root)
        .with_context(|| format!("failed to read checkpoint metadata block {metadata_root}"))?
        .with_context(|| format!("missing checkpoint metadata block {metadata_root}"))?;
    let (format, version, metadata): (&str, u64, CheckpointMetadata) =
        fvm_ipld_encoding::from_slice(&block).context("failed to decode checkpoint metadata")?;
    ensure!(format == FORMAT_NAME, "unsupported checkpoint format {format:?}");
    ensure!(version == FORMAT_VERSION, "unsupported checkpoint version {version}");
    ensure!(
        metadata.state_root == *state_root,
        "checkpoint metadata state root {} does not match CAR state root {state_root}",
        metadata.state_root
    );
    Ok(Some(metadata))
}

/// Writes the full reachable state DAG and returns a completed, rewound anonymous file.
/// The bundle root in metadata identifies the separately configured actor bundle.
pub fn write_checkpoint(store: &impl Blockstore, metadata: &CheckpointMetadata) -> Result<File> {
    let block = fvm_ipld_encoding::to_vec(&(FORMAT_NAME, FORMAT_VERSION, metadata))
        .context("failed to encode checkpoint metadata")?;
    let metadata_root = Cid::new_v1(DAG_CBOR, Code::Blake2b256.digest(&block));
    let mut writer = ForestCarWriter::temporary(&[metadata_root, metadata.state_root])?;
    writer.write_block(&metadata_root, &block)?;
    traverse_blockstore(
        store,
        &[metadata.state_root],
        |_| false,
        |cid, data| writer.write_block(cid, data).map_err(Into::into),
    )
    .context("failed to archive checkpoint state")?;
    writer.finish_into_file().context("failed to finish checkpoint archive")
}

mod base_fee_bytes {
    use fvm_ipld_encoding::strict_bytes;
    use serde::{Deserializer, Serializer};

    // DAG-CBOR unsigned integers are limited to 64 bits.
    pub(super) fn serialize<S: Serializer>(value: &u128, serializer: S) -> Result<S::Ok, S::Error> {
        strict_bytes::serialize(&value.to_be_bytes(), serializer)
    }

    pub(super) fn deserialize<'de, D: Deserializer<'de>>(
        deserializer: D,
    ) -> Result<u128, D::Error> {
        strict_bytes::deserialize(deserializer).map(u128::from_be_bytes)
    }
}
