use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{self, BufRead, Read};
#[cfg(unix)]
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Policy {
    version: u32,
    run_id: String,
    filesystem: Vec<PathGrant>,
    executables: Vec<String>,
    network: NetworkPolicy,
    limits: Limits,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct PathGrant {
    path: String,
    read: bool,
    write: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
enum NetworkPolicy {
    Deny,
    Allow { destinations: Vec<String> },
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Limits {
    timeout_ms: u64,
    max_stdout_bytes: usize,
    max_stderr_bytes: usize,
    memory_bytes: Option<u64>,
}

#[derive(Deserialize)]
struct Request {
    policy: Policy,
    executable: String,
    args: Vec<String>,
    cwd: String,
    #[serde(default)]
    destinations: Vec<String>,
}

#[derive(Serialize)]
struct ResultRecord {
    run_id: String,
    policy_version: u32,
    policy_digest: String,
    decision: String,
    reason: Option<String>,
    termination: String,
    exit_code: Option<i32>,
    stdout: String,
    stderr: String,
    stdout_truncated: bool,
    stderr_truncated: bool,
    elapsed_ms: u128,
}

fn policy_digest(policy: &Policy) -> String {
    let bytes = serde_json::to_vec(policy).unwrap_or_default();
    let hash = bytes.iter().fold(0xcbf29ce484222325_u64, |h, b| {
        (h ^ u64::from(*b)).wrapping_mul(0x100000001b3)
    });
    format!("fnv1a64:{hash:016x}")
}

fn denied(req: &Request, reason: &str) -> ResultRecord {
    ResultRecord {
        run_id: req.policy.run_id.clone(),
        policy_version: req.policy.version,
        policy_digest: policy_digest(&req.policy),
        decision: "deny".into(),
        reason: Some(reason.into()),
        termination: "denied".into(),
        exit_code: None,
        stdout: String::new(),
        stderr: String::new(),
        stdout_truncated: false,
        stderr_truncated: false,
        elapsed_ms: 0,
    }
}

fn canonical_existing(path: &Path) -> Result<PathBuf, String> {
    fs::canonicalize(path).map_err(|_| "path_missing_or_unresolvable".to_string())
}

fn validate(req: &Request) -> Result<(PathBuf, PathBuf), String> {
    if req.policy.version != 1 {
        return Err("unsupported_policy_version".into());
    }
    let exe = canonical_existing(Path::new(&req.executable))?;
    if !req
        .policy
        .executables
        .iter()
        .any(|allowed| canonical_existing(Path::new(allowed)).ok().as_ref() == Some(&exe))
    {
        return Err("executable_not_allowed".into());
    }
    let cwd = canonical_existing(Path::new(&req.cwd))?;
    let grants: Vec<_> = req
        .policy
        .filesystem
        .iter()
        .filter_map(|g| {
            let p = canonical_existing(Path::new(&g.path)).ok()?;
            Some((p, g.read, g.write))
        })
        .collect();
    if req
        .policy
        .filesystem
        .iter()
        .any(|grant| grant.write && !grant.read)
    {
        return Err("write_only_grant_unsupported".into());
    }
    if !grants
        .iter()
        .any(|(p, read, _)| *read && cwd.starts_with(p))
    {
        return Err("working_directory_outside_read_grants".into());
    }
    if matches!(req.policy.network, NetworkPolicy::Deny) && !req.destinations.is_empty() {
        return Err("network_denied".into());
    }
    if let NetworkPolicy::Allow { ref destinations } = req.policy.network {
        if req.destinations.iter().any(|d| !destinations.contains(d)) {
            return Err("network_destination_not_allowed".into());
        }
        if !req.destinations.is_empty() {
            return Err("network_destination_enforcement_unavailable".into());
        }
    }
    if req.policy.limits.timeout_ms == 0
        || req.policy.limits.max_stdout_bytes == 0
        || req.policy.limits.max_stderr_bytes == 0
    {
        return Err("invalid_resource_limits".into());
    }
    Ok((cwd, exe))
}

fn drain_capped<R: Read + Send + 'static>(
    mut reader: R,
    max: usize,
) -> std::thread::JoinHandle<(Vec<u8>, bool)> {
    std::thread::spawn(move || {
        let mut kept = Vec::with_capacity(max.min(8192));
        let mut truncated = false;
        let mut buf = [0_u8; 8192];
        loop {
            match reader.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let take = (max - kept.len()).min(n);
                    kept.extend_from_slice(&buf[..take]);
                    truncated |= take < n;
                }
            }
        }
        (kept, truncated)
    })
}

fn run(req: Request) -> ResultRecord {
    let start = Instant::now();
    let (cwd, executable) = match validate(&req) {
        Ok(p) => p,
        Err(e) => return denied(&req, &e),
    };
    let bwrap = match canonical_existing(Path::new("/usr/bin/bwrap")) {
        Ok(p) => p,
        Err(_) => return denied(&req, "sandbox_runtime_unavailable"),
    };
    let mut cmd = Command::new(bwrap);
    cmd.arg("--die-with-parent")
        .arg("--new-session")
        .arg("--unshare-all")
        .arg("--proc")
        .arg("/proc")
        .arg("--dev")
        .arg("/dev");
    for (source, destination, read, write) in req.policy.filesystem.iter().filter_map(|g| {
        canonical_existing(Path::new(&g.path))
            .ok()
            .map(|p| (p, PathBuf::from(&g.path), g.read, g.write))
    }) {
        if read || write {
            cmd.arg(if write { "--bind" } else { "--ro-bind" })
                .arg(source)
                .arg(destination);
        }
    }
    cmd.arg("--chdir")
        .arg(&cwd)
        .arg("--")
        .arg(&executable)
        .args(&req.args);
    cmd.env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    {
        let mem = req.policy.limits.memory_bytes;
        unsafe {
            cmd.pre_exec(move || {
                libc::umask(0o077);
                if libc::setpgid(0, 0) != 0 {
                    return Err(io::Error::last_os_error());
                }
                if let Some(bytes) = mem {
                    let lim = libc::rlimit {
                        rlim_cur: bytes as libc::rlim_t,
                        rlim_max: bytes as libc::rlim_t,
                    };
                    if libc::setrlimit(libc::RLIMIT_AS, &lim) != 0 {
                        return Err(io::Error::last_os_error());
                    }
                }
                Ok(())
            });
        }
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(_) => {
            let mut r = denied(&req, "launch_failed");
            r.elapsed_ms = start.elapsed().as_millis();
            return r;
        }
    };
    let stdout_reader = child
        .stdout
        .take()
        .map(|pipe| drain_capped(pipe, req.policy.limits.max_stdout_bytes));
    let stderr_reader = child
        .stderr
        .take()
        .map(|pipe| drain_capped(pipe, req.policy.limits.max_stderr_bytes));
    let deadline = start + Duration::from_millis(req.policy.limits.timeout_ms);
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(5)),
            _ => {
                #[cfg(unix)]
                unsafe {
                    libc::kill(-(child.id() as libc::pid_t), libc::SIGKILL);
                }
                let _ = child.kill();
                break child.wait().ok();
            }
        }
    };
    let timed_out = Instant::now() >= deadline && status.as_ref().is_some_and(|s| !s.success());
    let (out, stdout_truncated) = stdout_reader
        .and_then(|h| h.join().ok())
        .unwrap_or_default();
    let (err, stderr_truncated) = stderr_reader
        .and_then(|h| h.join().ok())
        .unwrap_or_default();
    let stdout = String::from_utf8_lossy(&out).into_owned();
    let stderr = String::from_utf8_lossy(&err).into_owned();
    let digest = policy_digest(&req.policy);
    ResultRecord {
        run_id: req.policy.run_id,
        policy_version: req.policy.version,
        policy_digest: digest,
        decision: "allow".into(),
        reason: None,
        termination: if timed_out {
            "timeout".into()
        } else if status.as_ref().is_some_and(|s| s.success()) {
            "exited".into()
        } else {
            "nonzero_exit".into()
        },
        exit_code: status.and_then(|s| s.code()),
        stdout,
        stderr,
        stdout_truncated,
        stderr_truncated,
        elapsed_ms: start.elapsed().as_millis(),
    }
}

fn main() {
    for line in io::stdin().lock().lines().map_while(Result::ok) {
        let result = match serde_json::from_str::<Request>(&line) {
            Ok(req) => run(req),
            Err(_) => ResultRecord {
                run_id: String::new(),
                policy_version: 0,
                policy_digest: String::new(),
                decision: "deny".into(),
                reason: Some("invalid_request".into()),
                termination: "denied".into(),
                exit_code: None,
                stdout: String::new(),
                stderr: String::new(),
                stdout_truncated: false,
                stderr_truncated: false,
                elapsed_ms: 0,
            },
        };
        println!(
            "{}",
            serde_json::to_string(&result).unwrap_or_else(|_| "{}".into())
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn policy_shape_is_versioned_and_network_defaults_are_explicit() {
        let policy = Policy {
            version: 1,
            run_id: "r".into(),
            filesystem: vec![],
            executables: vec![],
            network: NetworkPolicy::Deny,
            limits: Limits {
                timeout_ms: 1,
                max_stdout_bytes: 1,
                max_stderr_bytes: 1,
                memory_bytes: None,
            },
        };
        assert_eq!(serde_json::to_value(policy).unwrap()["version"], 1);
    }
}
