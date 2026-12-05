//! Windows-only security and lifecycle primitives used by the desktop supervisor.
use std::{
    ffi::c_void,
    mem::{size_of, zeroed},
    os::windows::{ffi::OsStrExt, io::AsRawHandle},
    path::{Path, PathBuf},
    process::Child,
    ptr::{null, null_mut},
    thread,
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::*,
    Security::{Authorization::*, Credentials::*, *},
    Storage::FileSystem::*,
    System::{JobObjects::*, Pipes::*, Threading::*},
};

fn wide(value: &std::ffi::OsStr) -> Vec<u16> {
    value.encode_wide().chain(Some(0)).collect()
}
fn error(context: &str) -> String {
    format!("{context}：{}", std::io::Error::last_os_error())
}

pub struct Handle(HANDLE);
// Each owned handle has one owner; Win32 handles may be used on another thread.
unsafe impl Send for Handle {}
impl Drop for Handle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

struct Descriptor(PSECURITY_DESCRIPTOR);
impl Drop for Descriptor {
    fn drop(&mut self) {
        unsafe {
            LocalFree(self.0);
        }
    }
}

fn private_descriptor(directory: bool) -> Result<Descriptor, String> {
    unsafe {
        let mut token = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 {
            return Err(error("无法读取当前用户"));
        }
        let token = Handle(token);
        let mut length = 0;
        GetTokenInformation(token.0, TokenUser, null_mut(), 0, &mut length);
        if length == 0 {
            return Err(error("无法读取用户标识大小"));
        }
        // Use aligned storage for TOKEN_USER and its variable-length SID.
        let mut storage =
            vec![0usize; (length as usize + size_of::<usize>() - 1) / size_of::<usize>()];
        if GetTokenInformation(
            token.0,
            TokenUser,
            storage.as_mut_ptr().cast(),
            length,
            &mut length,
        ) == 0
        {
            return Err(error("无法读取用户标识"));
        }
        let user = &*(storage.as_ptr().cast::<TOKEN_USER>());
        let mut sid_text = null_mut();
        if ConvertSidToStringSidW(user.User.Sid, &mut sid_text) == 0 {
            return Err(error("无法转换用户标识"));
        }
        let mut count = 0;
        while *sid_text.add(count) != 0 {
            count += 1;
        }
        let sid = String::from_utf16_lossy(std::slice::from_raw_parts(sid_text, count));
        LocalFree(sid_text.cast());
        let inherit = if directory { "OICI" } else { "" };
        let sddl = wide(std::ffi::OsStr::new(&format!(
            "D:P(A;{inherit};FA;;;{sid})(A;{inherit};FA;;;SY)"
        )));
        let mut descriptor = null_mut();
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            SDDL_REVISION_1,
            &mut descriptor,
            null_mut(),
        ) == 0
        {
            return Err(error("无法创建私有访问权限"));
        }
        Ok(Descriptor(descriptor))
    }
}

pub fn protect_directory(path: &Path) -> Result<(), String> {
    if std::fs::symlink_metadata(path)
        .map_err(|e| e.to_string())?
        .file_type()
        .is_symlink()
    {
        return Err("用户数据目录不能是符号链接".into());
    }
    let descriptor = private_descriptor(true)?;
    unsafe {
        let mut present = 0;
        let mut defaulted = 0;
        let mut acl = null_mut();
        if GetSecurityDescriptorDacl(descriptor.0, &mut present, &mut acl, &mut defaulted) == 0
            || present == 0
            || acl.is_null()
        {
            return Err(error("无法读取私有访问权限"));
        }
        let result = SetNamedSecurityInfoW(
            wide(path.as_os_str()).as_ptr(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
            null_mut(),
            null_mut(),
            acl,
            null_mut(),
        );
        if result != ERROR_SUCCESS {
            return Err(format!("无法保护用户目录（Windows {result}）"));
        }
    }
    Ok(())
}

pub fn credential(service: &str, create: impl FnOnce() -> String) -> Result<String, String> {
    let target = wide(std::ffi::OsStr::new(service));
    unsafe {
        let mut credential = null_mut();
        if CredReadW(target.as_ptr(), CRED_TYPE_GENERIC, 0, &mut credential) != 0 {
            let value = &*credential;
            let result = if value.CredentialBlobSize == 0
                || value.CredentialBlobSize > 4096
                || value.CredentialBlob.is_null()
            {
                Err("Windows 凭据格式无效".to_string())
            } else {
                String::from_utf8(
                    std::slice::from_raw_parts(
                        value.CredentialBlob,
                        value.CredentialBlobSize as usize,
                    )
                    .to_vec(),
                )
                .map_err(|_| "Windows 凭据编码无效".to_string())
            };
            CredFree(credential.cast());
            return result;
        }
        if GetLastError() != ERROR_NOT_FOUND {
            return Err(error("无法读取 Windows Credential Manager"));
        }
        let created = create();
        let mut target = target;
        let mut username = wide(std::ffi::OsStr::new("tliao"));
        let mut record: CREDENTIALW = zeroed();
        record.Type = CRED_TYPE_GENERIC;
        record.TargetName = target.as_mut_ptr();
        record.UserName = username.as_mut_ptr();
        record.CredentialBlobSize = created.len() as u32;
        record.CredentialBlob = created.as_ptr() as *mut u8;
        record.Persist = CRED_PERSIST_LOCAL_MACHINE;
        if CredWriteW(&record, 0) == 0 {
            return Err(error("无法写入 Windows Credential Manager"));
        }
        Ok(created)
    }
}

pub struct Job(Handle);
impl Job {
    pub fn attach(child: &Child) -> Result<Self, String> {
        unsafe {
            let handle = CreateJobObjectW(null(), null());
            if handle.is_null() {
                return Err(error("无法创建 Hub 进程组"));
            }
            let job = Self(Handle(handle));
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                (&info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast::<c_void>(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            ) == 0
            {
                return Err(error("无法保护 Hub 进程组"));
            }
            if AssignProcessToJobObject(handle, child.as_raw_handle()) == 0 {
                return Err(error("无法托管 Hub 进程树"));
            }
            Ok(job)
        }
    }
}

pub struct IdentityListener(Handle);
impl IdentityListener {
    pub fn create(suffix: &str) -> Result<(PathBuf, Self), String> {
        let path = PathBuf::from(format!(r"\\.\pipe\tliao-bootstrap-{suffix}"));
        let descriptor = private_descriptor(false)?;
        let attributes = SECURITY_ATTRIBUTES {
            nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: descriptor.0,
            bInheritHandle: 0,
        };
        unsafe {
            let handle = CreateNamedPipeW(
                wide(path.as_os_str()).as_ptr(),
                PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
                1,
                8192,
                8192,
                0,
                &attributes,
            );
            if handle == INVALID_HANDLE_VALUE {
                return Err(error("无法创建 Hub 身份通道"));
            }
            Ok((path, Self(Handle(handle))))
        }
    }

    pub fn read(self, expected_pid: u32) -> Result<Vec<u8>, String> {
        let deadline = Instant::now() + Duration::from_secs(20);
        unsafe {
            loop {
                if ConnectNamedPipe(self.0 .0, null_mut()) != 0 {
                    break;
                }
                let code = GetLastError();
                if code == ERROR_PIPE_CONNECTED {
                    break;
                }
                if code != ERROR_PIPE_LISTENING && code != ERROR_NO_DATA {
                    return Err(error("Hub 身份连接失败"));
                }
                if Instant::now() >= deadline {
                    return Err("Hub 身份握手超时".into());
                }
                thread::sleep(Duration::from_millis(20));
            }
            let mut actual_pid = 0;
            if GetNamedPipeClientProcessId(self.0 .0, &mut actual_pid) == 0
                || actual_pid != expected_pid
            {
                return Err("Hub 身份通道客户端不属于本次启动".into());
            }
            let mut raw = Vec::new();
            let mut chunk = [0u8; 1024];
            let read_deadline = Instant::now() + Duration::from_secs(2);
            loop {
                let mut size = 0;
                if ReadFile(
                    self.0 .0,
                    chunk.as_mut_ptr(),
                    chunk.len() as u32,
                    &mut size,
                    null_mut(),
                ) != 0
                {
                    raw.extend_from_slice(&chunk[..size as usize]);
                    if raw.len() > 8192 {
                        return Err("Hub 身份证明过大".into());
                    }
                    if raw.contains(&b'\n') {
                        let receipt = b"received\n";
                        let mut written = 0;
                        if WriteFile(
                            self.0 .0,
                            receipt.as_ptr(),
                            receipt.len() as u32,
                            &mut written,
                            null_mut(),
                        ) == 0
                            || written != receipt.len() as u32
                        {
                            return Err(error("无法确认 Hub 身份证明接收"));
                        }
                        let mut ack = Vec::new();
                        while Instant::now() < read_deadline {
                            let mut size = 0;
                            if ReadFile(
                                self.0 .0,
                                chunk.as_mut_ptr(),
                                chunk.len() as u32,
                                &mut size,
                                null_mut(),
                            ) != 0
                            {
                                ack.extend_from_slice(&chunk[..size as usize]);
                                if ack == b"ack\n" {
                                    return Ok(raw);
                                }
                                if ack.len() >= 4 {
                                    return Err("Hub 身份接收确认无效".into());
                                }
                            } else if GetLastError() != ERROR_NO_DATA {
                                return Err(error("Hub 身份接收确认失败"));
                            }
                            thread::sleep(Duration::from_millis(10));
                        }
                        return Err("Hub 身份接收确认超时".into());
                    }
                } else {
                    let code = GetLastError();
                    if code != ERROR_NO_DATA {
                        return Err(error("无法读取完整 Hub 身份证明"));
                    }
                }
                if Instant::now() >= read_deadline {
                    return Err("Hub 身份证明读取超时".into());
                }
                thread::sleep(Duration::from_millis(10));
            }
        }
    }
}

pub fn replace_file(source: &Path, destination: &Path) -> Result<(), String> {
    unsafe {
        if MoveFileExW(
            wide(source.as_os_str()).as_ptr(),
            wide(destination.as_os_str()).as_ptr(),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        ) == 0
        {
            return Err(error("无法原子保存设置"));
        }
    }
    Ok(())
}
