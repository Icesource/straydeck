//! Bounded local intent transport between DD-051 desktop roles.
//!
//! The bus carries commands only.  Card/workbench/resource/terminal state must
//! stay in serve + control-plane.sqlite and is deliberately absent here.

use crate::desktop_role::DesktopRole;
use serde::{Deserialize, Serialize};
use std::collections::{HashSet, VecDeque};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::thread::JoinHandle;
use std::time::Duration;

const PROTOCOL_VERSION: u8 = 1;
const MAX_DATAGRAM: usize = 16 * 1024;
const MAX_RECENT_COMMANDS: usize = 256;
static NEXT_COMMAND: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "action", content = "payload", rename_all = "snake_case")]
pub enum HostCommand {
    OpenDashboard {
        sid: Option<String>,
    },
    OpenWorkSurface {
        sid: String,
        view: Option<String>,
        name: Option<String>,
        band: Option<String>,
    },
    Quit,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CommandEnvelope {
    pub version: u8,
    pub command_id: String,
    #[serde(flatten)]
    pub command: HostCommand,
}

impl CommandEnvelope {
    pub fn new(command: HostCommand) -> Self {
        Self {
            version: PROTOCOL_VERSION,
            command_id: format!(
                "{}:{}",
                std::process::id(),
                NEXT_COMMAND.fetch_add(1, Ordering::Relaxed)
            ),
            command,
        }
    }
}

pub fn socket_path(role: DesktopRole, namespace: &str) -> PathBuf {
    #[cfg(target_os = "macos")]
    let uid = unsafe { libc::getuid() };
    #[cfg(not(target_os = "macos"))]
    let uid = 0_u32;
    std::env::temp_dir().join(format!(
        "claude-stray-{uid}-{namespace}-{}.sock",
        role.as_str()
    ))
}

pub struct CommandBus {
    role: DesktopRole,
    namespace: String,
    socket_path: PathBuf,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl CommandBus {
    pub fn bind(
        role: DesktopRole,
        namespace: &str,
    ) -> io::Result<(Self, mpsc::Receiver<CommandEnvelope>)> {
        let path = socket_path(role, namespace);
        if path.exists() {
            std::fs::remove_file(&path)?;
        }
        let socket = std::os::unix::net::UnixDatagram::bind(&path)?;
        socket.set_read_timeout(Some(Duration::from_millis(100)))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        }
        let stop = Arc::new(AtomicBool::new(false));
        let stop_worker = Arc::clone(&stop);
        let (tx, rx) = mpsc::channel();
        let thread = std::thread::Builder::new()
            .name(format!("stray-{}-bus", role.as_str()))
            .spawn(move || {
                let mut buf = vec![0_u8; MAX_DATAGRAM + 1];
                let mut recent_order = VecDeque::new();
                let mut recent = HashSet::new();
                while !stop_worker.load(Ordering::Relaxed) {
                    let size = match socket.recv(&mut buf) {
                        Ok(size) => size,
                        Err(err)
                            if matches!(
                                err.kind(),
                                io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                            ) =>
                        {
                            continue
                        }
                        Err(err) => {
                            eprintln!("[shell] {role:?} bus receive failed: {err}");
                            break;
                        }
                    };
                    if size > MAX_DATAGRAM {
                        eprintln!("[shell] {role:?} bus rejected oversized command");
                        continue;
                    }
                    let Ok(envelope) = serde_json::from_slice::<CommandEnvelope>(&buf[..size])
                    else {
                        eprintln!("[shell] {role:?} bus rejected malformed command");
                        continue;
                    };
                    if envelope.version != PROTOCOL_VERSION || envelope.command_id.is_empty() {
                        eprintln!(
                            "[shell] {role:?} bus rejected version/id for {}",
                            envelope.command_id
                        );
                        continue;
                    }
                    if !recent.insert(envelope.command_id.clone()) {
                        continue;
                    }
                    recent_order.push_back(envelope.command_id.clone());
                    if recent_order.len() > MAX_RECENT_COMMANDS {
                        if let Some(old) = recent_order.pop_front() {
                            recent.remove(&old);
                        }
                    }
                    if tx.send(envelope).is_err() {
                        break;
                    }
                }
            })?;
        Ok((
            Self {
                role,
                namespace: namespace.to_string(),
                socket_path: path,
                stop,
                thread: Some(thread),
            },
            rx,
        ))
    }

    pub fn send(
        namespace: &str,
        target: DesktopRole,
        command: HostCommand,
    ) -> io::Result<String> {
        let target_path = socket_path(target, namespace);
        let envelope = CommandEnvelope::new(command);
        Self::send_envelope(&target_path, &envelope)?;
        Ok(envelope.command_id)
    }

    fn send_envelope(target_path: &Path, envelope: &CommandEnvelope) -> io::Result<()> {
        let bytes = serde_json::to_vec(envelope)
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        if bytes.len() > MAX_DATAGRAM {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "desktop command exceeds bounded datagram size",
            ));
        }
        let socket = std::os::unix::net::UnixDatagram::unbound()?;
        socket.send_to(&bytes, target_path)?;
        Ok(())
    }

    pub fn role(&self) -> DesktopRole {
        self.role
    }

    pub fn namespace(&self) -> &str {
        &self.namespace
    }
}

impl Drop for CommandBus {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
        let _ = std::fs::remove_file(&self.socket_path);
    }
}

#[cfg(test)]
mod tests {
    use super::{socket_path, CommandBus, CommandEnvelope, HostCommand};
    use crate::desktop_role::DesktopRole;
    use std::os::unix::net::UnixDatagram;
    use std::time::Duration;

    fn namespace(name: &str) -> String {
        format!(
            "{name}-{}-{}",
            std::process::id(),
            super::NEXT_COMMAND.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        )
    }

    #[test]
    fn roles_exchange_intent_without_state_replication() {
        let ns = namespace("exchange");
        let (_board, rx) = CommandBus::bind(DesktopRole::Board, &ns).unwrap();
        let id = CommandBus::send(
            &ns,
            DesktopRole::Board,
            HostCommand::OpenDashboard {
                sid: Some("card-session".into()),
            },
        )
        .unwrap();
        let got = rx.recv_timeout(Duration::from_secs(1)).unwrap();
        assert_eq!(got.command_id, id);
        assert_eq!(
            got.command,
            HostCommand::OpenDashboard {
                sid: Some("card-session".into())
            }
        );
        let encoded = serde_json::to_string(&got).unwrap();
        assert!(!encoded.contains("resources"));
        assert!(!encoded.contains("terminals"));
        assert!(!encoded.contains("workbench"));
    }

    #[test]
    fn duplicate_command_ids_are_delivered_once() {
        let ns = namespace("dedupe");
        let (_overlay, rx) = CommandBus::bind(DesktopRole::Overlay, &ns).unwrap();
        let envelope = CommandEnvelope {
            version: 1,
            command_id: "sender:42".into(),
            command: HostCommand::Quit,
        };
        let path = socket_path(DesktopRole::Overlay, &ns);
        CommandBus::send_envelope(&path, &envelope).unwrap();
        CommandBus::send_envelope(&path, &envelope).unwrap();
        assert_eq!(
            rx.recv_timeout(Duration::from_secs(1)).unwrap().command_id,
            "sender:42"
        );
        assert!(rx.recv_timeout(Duration::from_millis(200)).is_err());
    }

    #[test]
    fn stale_socket_is_replaced_only_by_the_role_owner() {
        let ns = namespace("stale");
        let path = socket_path(DesktopRole::Board, &ns);
        std::fs::write(&path, "stale").unwrap();
        let (_board, _rx) = CommandBus::bind(DesktopRole::Board, &ns).unwrap();
        assert!(path.exists());
    }

    #[test]
    fn malformed_and_wrong_version_commands_are_not_delivered() {
        let ns = namespace("invalid");
        let (_board, rx) = CommandBus::bind(DesktopRole::Board, &ns).unwrap();
        let socket = UnixDatagram::unbound().unwrap();
        let path = socket_path(DesktopRole::Board, &ns);
        socket.send_to(b"not-json", &path).unwrap();
        socket
            .send_to(
                br#"{"version":99,"command_id":"old:1","action":"quit"}"#,
                &path,
            )
            .unwrap();
        socket
            .send_to(
                br#"{"version":1,"command_id":"unknown:1","action":"write_state"}"#,
                &path,
            )
            .unwrap();
        assert!(rx.recv_timeout(Duration::from_millis(250)).is_err());
    }

    #[test]
    fn oversized_command_is_rejected_before_transport() {
        let ns = namespace("oversized");
        let path = socket_path(DesktopRole::Overlay, &ns);
        let envelope = CommandEnvelope {
            version: 1,
            command_id: "sender:oversized".into(),
            command: HostCommand::OpenWorkSurface {
                sid: "x".repeat(super::MAX_DATAGRAM),
                view: None,
                name: None,
                band: None,
            },
        };
        let error = CommandBus::send_envelope(&path, &envelope).unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
    }
}
