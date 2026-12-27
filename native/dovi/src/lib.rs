//! Local ABI between CutForge and libdovi. Paths here are resolved by the host,
//! never passed directly from the plan. No callbacks, shared state or network.
use anyhow::{bail, ensure, Context, Result};
use dolby_vision::rpu::extension_metadata::blocks::{ExtMetadataBlock, ExtMetadataBlockLevel1};
use dolby_vision::rpu::generate::{GenerateConfig, VideoShot};
use dolby_vision::rpu::utils::parse_rpu_file;
use dolby_vision::utils::nits_to_pq_12_bit;
use dolby_vision::xml::{CmXmlParser, XmlParserOpts};
use hdr10plus::metadata::{PeakBrightnessSource as Peak, VariablePeakBrightness};
use hdr10plus::metadata_json::MetadataJsonRoot;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::ffi::{c_char, CStr, CString};

fn field<'a>(r: &'a Value, key: &str) -> Result<&'a str> {
    r[key].as_str().with_context(|| format!("missing {key}"))
}
fn number(r: &Value, key: &str) -> Result<u64> {
    r[key].as_u64().with_context(|| format!("missing {key}"))
}

// Match quietvoid's 2.3.5 generator for the four peak policies. Retain scene
// starts and compare the resulting bytes against the separately built CLI.
fn hdr10plus(r: &Value, c: &mut GenerateConfig) -> Result<()> {
    let meta = MetadataJsonRoot::from_file(field(r, "hdr10plus")?)?;
    let source = match field(r, "peak")? {
        "histogram" => Peak::Histogram,
        "histogram99" => Peak::Histogram99,
        "max-scl" => Peak::MaxScl,
        "max-scl-luminance" => Peak::MaxSclLuminance,
        _ => bail!("unknown peak source"),
    };
    let starts = meta.scene_info_summary.scene_first_frame_index;
    let lengths = meta.scene_info_summary.scene_frame_numbers;
    ensure!(
        !starts.is_empty() && starts.len() == lengths.len(),
        "invalid scene summary"
    );
    ensure!(
        c.shots.is_empty() && c.length == 0,
        "HDR10+ supplies its own shots and length"
    );
    c.length = meta.scene_info.len();
    ensure!(
        c.length > 0 && c.length as u64 == number(r, "frames")?,
        "HDR10+ length mismatch"
    );
    for (i, start) in starts.iter().enumerate() {
        let f = start
            .checked_sub(starts[0])
            .context("invalid scene order")?;
        let m = meta
            .scene_info
            .get(f)
            .context("scene outside HDR10+ metadata")?;
        let end = f.checked_add(lengths[i]).context("scene length overflow")?;
        ensure!(end <= c.length && end > f, "invalid scene length");
        for (offset, row) in meta.scene_info[f..end].iter().enumerate() {
            let luma = &row.luminance_parameters;
            let hist = &luma.luminance_distributions;
            ensure!(row.number_of_windows == 1, "expected single-window HDR10+");
            ensure!(
                row.scene_frame_index == offset
                    && row.scene_id == m.scene_id
                    && meta.scene_info[0]
                        .sequence_frame_index
                        .checked_add(f + offset)
                        == Some(row.sequence_frame_index),
                "inconsistent HDR10+ scene or frame indices at {}",
                f + offset
            );
            ensure!(
                luma.max_scl.len() == 3
                    && !hist.distribution_values.is_empty()
                    && hist.distribution_values.len() == hist.distribution_index.len()
                    && luma
                        .max_scl
                        .iter()
                        .chain(hist.distribution_values.iter())
                        .all(|v| *v <= 100000)
                    && luma.average_rgb <= 100000,
                "invalid HDR10+ statistics at {}",
                f + offset
            );
        }
        let peak = m.peak_brightness_nits(source).context("missing peak")?;
        let avg = m.luminance_parameters.average_rgb as f64 / 10.0;
        ensure!(
            peak <= 10000. && avg <= 10000.,
            "HDR10+ measurement exceeds PQ range"
        );
        let l1 = ExtMetadataBlockLevel1::from_stats_cm_version(
            0,
            nits_to_pq_12_bit(peak.round()),
            nits_to_pq_12_bit(avg.round()),
            c.l1_avg_pq_cm_version.unwrap_or(c.cm_version),
        );
        c.shots.push(VideoShot {
            start: f,
            duration: lengths[i],
            metadata_blocks: vec![ExtMetadataBlock::Level1(l1)],
            ..Default::default()
        });
    }
    Ok(())
}
fn generate(r: &Value) -> Result<Value> {
    let mut c = if let Some(xml) = r["xml"].as_str() {
        CmXmlParser::parse_file(
            xml,
            XmlParserOpts {
                canvas_width: Some(number(r, "width")?.try_into()?),
                canvas_height: Some(number(r, "height")?.try_into()?),
            },
        )?
        .config
    } else {
        let mut unknown = Vec::new();
        let mut c: GenerateConfig =
            serde_ignored::deserialize(&r["config"], |p| unknown.push(p.to_string()))?;
        ensure!(unknown.is_empty(), "unsupported config fields: {unknown:?}");
        c.l1_avg_pq_cm_version.get_or_insert(c.cm_version);
        if !r["hdr10plus"].is_null() {
            hdr10plus(r, &mut c)?;
        }
        if c.shots.is_empty() {
            c.shots.push(VideoShot {
                start: 0,
                duration: c.length,
                ..Default::default()
            });
        }
        c.fixup_l1();
        c
    };
    // Record In is allowed to be the first program timecode in XML.
    let origin = if r["xml"].is_string() {
        c.shots.first().map_or(0, |s| s.start)
    } else {
        0
    };
    let mut cursor = 0usize;
    for shot in &c.shots {
        ensure!(
            shot.start.checked_sub(origin) == Some(cursor) && shot.duration > 0,
            "expected contiguous positive shot at {cursor}"
        );
        let mut offsets = BTreeSet::new();
        for e in &shot.frame_edits {
            ensure!(
                e.edit_offset < shot.duration && offsets.insert(e.edit_offset),
                "invalid frame edit at {cursor}"
            );
        }
        cursor = cursor
            .checked_add(shot.duration)
            .context("shot duration overflow")?;
    }
    if c.length == 0 {
        c.length = cursor;
    }
    ensure!(
        cursor == c.length && cursor > 0 && cursor as u64 == number(r, "frames")?,
        "RPU count {cursor}, config length {}, expected {}",
        c.length,
        r["frames"]
    );
    if let Some(out) = r["output"].as_str() {
        c.write_rpus(out)?;
    }
    Ok(serde_json::to_value(c)?)
}
fn run(input: &[u8]) -> Result<Value> {
    let r: Value = serde_json::from_slice(input)?;
    match field(&r, "action")? {
        "version" => {
            Ok(json!({"libdovi":"3.5.0","hdr10plus":"2.1.5","bridge":env!("CARGO_PKG_VERSION")}))
        }
        "parse" => {
            let frames = parse_rpu_file(field(&r, "path")?)?;
            ensure!(!frames.is_empty(), "empty RPU stream");
            Ok(serde_json::to_value(frames)?)
        }
        "generate" => generate(&r),
        other => bail!("unsupported action {other}"),
    }
}

/// # Safety
/// `input` must remain a valid NUL-terminated string for this call.
#[no_mangle]
pub unsafe extern "C" fn cutforge_dovi_call(input: *const c_char) -> *mut c_char {
    let reply = std::panic::catch_unwind(|| {
        if input.is_null() {
            bail!("null request");
        }
        run(CStr::from_ptr(input).to_bytes())
    });
    let envelope = match reply {
        Ok(Ok(v)) => json!({"result":v}),
        Ok(Err(e)) => json!({"error":format!("{e:#}")}),
        Err(_) => json!({"error":"libdovi rejected input (caught panic)"}),
    };
    CString::new(envelope.to_string()).unwrap().into_raw()
}
/// # Safety
/// Only pass a pointer from cutforge_dovi_call, exactly once.
#[no_mangle]
pub unsafe extern "C" fn cutforge_dovi_free(ptr: *mut c_char) {
    if !ptr.is_null() {
        drop(CString::from_raw(ptr));
    }
}
