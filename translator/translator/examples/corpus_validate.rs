//! cargo run --example corpus_validate -- validation/fixtures/public tests/fixtures
//! Default mode requires valid SPIR-V from every file. Use --check-fixtures
//! to also check this checkout's rejection diagnostics and unsupported probes.
use metal2vulkan::{passes::Stage, translate_sanitized_native};
use std::{
    fs, io,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
    thread,
    time::Instant,
};

fn collect(path: &Path, files: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        let path = entry.path();
        if kind.is_dir() {
            collect(&path, files)?;
        } else if kind.is_file() && path.extension().is_some_and(|ext| ext == "ll") {
            files.push(path);
        }
    }
    Ok(())
}

// A combined library still has mesh-only definitions after object lowering.
// Those handles use AIR address space 7, which the kernel emitter cannot parse.
fn without_mesh_functions(source: &str) -> String {
    let mut skip = false;
    let mut result = String::new();
    for line in source.lines() {
        let text = line.trim_start();
        if text.starts_with("define ") && text.contains("addrspace(7)") {
            skip = true;
        }
        if skip {
            if text.starts_with('}') {
                skip = false;
            }
            continue;
        }
        if text.starts_with("declare ") && text.contains("addrspace(7)") {
            continue;
        }
        result.push_str(line);
        result.push('\n');
    }
    result
}

fn validate(path: &Path, scratch: &Path) -> Result<(), String> {
    let source = fs::read_to_string(path).map_err(|e| e.to_string())?;
    if let Some(entry) = metal2vulkan::meta::entry_name(&source, "mesh") {
        use metal2vulkan::mesh_lower::*;
        let mesh = if let Some(object) = metal2vulkan::meta::entry_name(&source, "object") {
            let stride = record_stride(payload_len(&source, &object)?);
            let mesh = lower_mesh_linked(&source, &entry, Link::Object, stride, 1024)?;
            let kernel = lower_object(&source, &object, &mesh.layout, mesh.tr, stride)?;
            validate_stage(&without_mesh_functions(&kernel), Stage::Kernel, scratch)
                .map_err(|e| format!("object: {e}"))?;
            mesh
        } else {
            lower_mesh(&source, &entry)?
        };
        validate_stage(&mesh.kernel_ll, Stage::Kernel, scratch)?;
        return validate_stage(&mesh.vertex_ll, Stage::Vertex, scratch);
    }
    let stage = if source.contains("!air.vertex =") {
        Stage::Vertex
    } else if source.contains("!air.fragment =") {
        Stage::Fragment
    } else {
        Stage::Kernel
    };
    validate_stage(&source, stage, scratch)
}

fn validate_stage(source: &str, stage: Stage, scratch: &Path) -> Result<(), String> {
    let bytes = match translate_sanitized_native(source, stage, scratch) {
        Err(error)
            if error.contains("pointer placeholder for a field of a local object")
                && !error.contains("broke contract") =>
        {
            let retry = metal2vulkan::inline_and_forward_object_fields(source).ok_or(error)?;
            metal2vulkan::translate_native_no_retry(&retry, stage)?
        }
        result => result?,
    };
    let output = scratch.join("shader.spv");
    fs::write(&output, bytes).map_err(|e| e.to_string())?;
    let result = Command::new("spirv-val")
        .args(["--target-env", "vulkan1.2"])
        .arg(output)
        .output()
        .map_err(|e| format!("spirv-val: {e}"))?;
    if !result.status.success() {
        return Err(format!(
            "spirv-val {}: {}",
            result.status,
            String::from_utf8_lossy(&result.stderr).trim()
        ));
    }
    Ok(())
}

// These cases have no SPIR-V to validate. Require the specific diagnostic,
// including the pass for the invalid GEP. Unexpected success also needs review.
fn rejection(path: &Path) -> Option<&'static str> {
    let relative = path
        .strip_prefix(env!("CARGO_MANIFEST_DIR"))
        .ok()?
        .to_str()?;
    match relative {
        // byte_image.rs and hwrt_rt_stages.rs explicitly require rejection.
        "src/native/tests/fixtures/rsprobe/P10_load_float_bytegep.ll" => {
            Some("pass 'native emission' broke contract: OpInBoundsAccessChain")
        }
        "src/native/tests/fixtures/rsprobe/P11_store_float_bytegep.ll" => {
            Some("native emitter: owned UConvert source and result shapes are inconsistent")
        }
        "tests/fixtures/hwrt/rt3b-rq_aos.ll" => {
            Some("dynamically indexed field: true, heap load: true")
        }
        "tests/fixtures/hwrt/rt3b-rq_sel.ll" => {
            Some("dynamically indexed field: false, heap load: true")
        }
        // Unsupported standalone AIR operations in the function pointer and
        // local pointer forwarding probes.
        "tests/fixtures/app_shapes/fnptr1.ll" => {
            Some("unsupported indirect call through function pointer")
        }
        "tests/fixtures/local_pointer_fields/branch_store_does_not_dominate.ll" => {
            Some("pointer icmp is only supported against null")
        }
        _ => None,
    }
}

fn main() -> io::Result<ExitCode> {
    std::env::set_var("METAL2VULKAN_VERIFY_PASSES", "1");
    let start = Instant::now();
    let mut files = Vec::new();
    let mut args = std::env::args_os().skip(1).peekable();
    let fixtures = args.next_if(|arg| arg == "--check-fixtures").is_some();
    for dir in args {
        collect(&fs::canonicalize(dir)?, &mut files)?;
    }
    if files.is_empty() {
        eprintln!("No .ll inputs. Usage: corpus_validate [--check-fixtures] DIR [DIR ...]");
        return Ok(ExitCode::FAILURE);
    }
    files.sort();
    files.dedup();
    let workers = thread::available_parallelism()?.get().min(files.len());
    let mut rejected = 0;
    let queue = std::sync::Mutex::new(files.iter());
    let failures = thread::scope(|scope| -> io::Result<usize> {
        let handles: Vec<_> = (0..workers)
            .map(|worker| {
                let queue = &queue;
                scope.spawn(move || -> io::Result<(usize, usize)> {
                    let scratch = std::env::temp_dir()
                        .join(format!("m2v-corpus-{}-{worker}", std::process::id()));
                    fs::create_dir(&scratch)?;
                    let mut failed = 0;
                    let mut expected = 0;
                    loop {
                        let next = queue.lock().unwrap().next();
                        let Some(path) = next else { break };
                        let diagnostic = if fixtures { rejection(path) } else { None };
                        match (validate(path, &scratch), diagnostic) {
                            (Ok(()), None) => continue,
                            (Err(error), Some(reason)) if error.contains(reason) => {
                                eprintln!("REJECT {}: {reason}", path.display());
                                expected += 1;
                                continue;
                            }
                            (Err(error), _) => eprintln!("FAIL {}: {error}", path.display()),
                            (Ok(()), Some(reason)) => {
                                eprintln!("FAIL {}: expected rejection: {reason}", path.display())
                            }
                        }
                        failed += 1;
                    }
                    fs::remove_dir_all(scratch)?;
                    Ok((failed, expected))
                })
            })
            .collect();
        let mut failures = 0;
        for handle in handles {
            let (failed, expected) = handle.join().unwrap()?;
            rejected += expected;
            failures += failed;
        }
        Ok(failures)
    })?;
    println!("{} validated, {rejected} expected rejections, {failures} failed, {} total ({workers} workers, {:.2?})",files.len()-failures-rejected,files.len(),start.elapsed());
    Ok(if failures == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}
