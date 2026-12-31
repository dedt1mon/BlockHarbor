//! Manual dispatch for matchmaking and invitations. The SDK owns the outer
//! callback until FreeLastCallback. Never reinterpret an untrusted string as
//! a command line or assume that a fixed-size callback array is terminated.
use std::mem::{offset_of, size_of, MaybeUninit};
use steamworks_sys as s;

pub(super) const COMPLETE: i32 = s::SteamAPICallCompleted_t_k_iCallback as i32;
const INVITE: i32 = s::LobbyInvite_t_k_iCallback as i32;
const JOIN: i32 = s::GameLobbyJoinRequested_t_k_iCallback as i32;
const RICH: i32 = s::GameRichPresenceJoinRequested_t_k_iCallback as i32;
const CREATED: i32 = s::LobbyCreated_t_k_iCallback as i32;
const ENTERED: i32 = s::LobbyEnter_t_k_iCallback as i32;

pub(super) struct Completion {
    pub handle: u64,
    kind: i32,
    len: usize,
}

pub(super) enum Notice {
    OverlayOpened,
    Complete(Completion),
    Invite {
        sender: u64,
        lobby: u64,
        accepted: bool,
    },
}

fn unsigned<const N: usize>(data: &[u8], offset: usize) -> Option<[u8; N]> {
    data.get(offset..offset.checked_add(N)?)?.try_into().ok()
}

fn id(bytes: &[u8], offset: usize) -> Option<u64> {
    Some(u64::from_ne_bytes(unsigned(bytes, offset)?))
}

fn decode(kind: i32, bytes: &[u8], app: u32) -> Option<Notice> {
    match kind {
        COMPLETE if bytes.len() == size_of::<s::SteamAPICallCompleted_t>() => {
            use s::SteamAPICallCompleted_t as C;
            Some(Notice::Complete(Completion {
                handle: id(bytes, offset_of!(C, m_hAsyncCall))?,
                kind: i32::from_ne_bytes(unsigned(bytes, offset_of!(C, m_iCallback))?),
                len: u32::from_ne_bytes(unsigned(bytes, offset_of!(C, m_cubParam))?) as usize,
            }))
        }
        INVITE if bytes.len() == size_of::<s::LobbyInvite_t>() => {
            use s::LobbyInvite_t as C;
            if id(bytes, offset_of!(C, m_ulGameID))? != u64::from(app) {
                return None;
            }
            Some(Notice::Invite {
                accepted: false,
                sender: id(bytes, offset_of!(C, m_ulSteamIDUser))?,
                lobby: id(bytes, offset_of!(C, m_ulSteamIDLobby))?,
            })
        }
        JOIN if bytes.len() == size_of::<s::GameLobbyJoinRequested_t>() => {
            use s::GameLobbyJoinRequested_t as C;
            Some(Notice::Invite {
                accepted: true,
                sender: id(bytes, offset_of!(C, m_steamIDFriend))?,
                lobby: id(bytes, offset_of!(C, m_steamIDLobby))?,
            })
        }
        _ => None,
    }
}

/// # Safety
/// The caller must pass a live callback obtained from Steam manual dispatch.
pub(super) unsafe fn notice(raw: &s::CallbackMsg_t, app: u32) -> Option<Notice> {
    let len = raw.m_cubParam as usize;
    if raw.m_pubParam.is_null() || !(1..=512).contains(&len) {
        return None;
    }
    if raw.m_iCallback == s::GameOverlayActivated_t_k_iCallback as i32 {
        use s::GameOverlayActivated_t as C;
        if len != size_of::<C>() {
            return None;
        }
        let data = raw.m_pubParam.cast::<C>();
        // SAFETY: read just the two fields of this live SDK callback, never
        // project padding or the native bool as initialized Rust data.
        let (active, id) = unsafe {
            (
                (&raw const (*data).m_bActive).read_unaligned(),
                (&raw const (*data).m_nAppID).read_unaligned(),
            )
        };
        return (active == 1 && id == app).then_some(Notice::OverlayOpened);
    }
    if raw.m_iCallback == RICH {
        use s::GameRichPresenceJoinRequested_t as C;
        if len != size_of::<C>() {
            return None;
        }
        let data = raw.m_pubParam.cast::<C>();
        // SAFETY: the packed layout is verified above. Do not construct a
        // Rust slice spanning uninitialized bytes after the string terminator.
        let sender = unsafe {
            (&raw const (*data).m_steamIDFriend)
                .cast::<u64>()
                .read_unaligned()
        };
        let field = unsafe { (&raw const (*data).m_rgchConnect).cast::<u8>() };
        let mut bytes = [0; 256];
        for i in 0..bytes.len() {
            // SAFETY: connect is a 256 byte field. Stop at the first NUL.
            bytes[i] = unsafe { field.add(i).read() };
            if bytes[i] == 0 {
                let value = std::str::from_utf8(&bytes[..i]).ok()?;
                return Some(Notice::Invite {
                    sender,
                    accepted: true,
                    lobby: super::parse_presence(value)?,
                });
            }
        }
        return None;
    }
    if !matches!(raw.m_iCallback, COMPLETE | INVITE | JOIN) {
        return None;
    }
    // SAFETY: these SDK messages contain only ID and size fields without
    // padding. The callback remains live until FreeLastCallback.
    let bytes = unsafe { std::slice::from_raw_parts(raw.m_pubParam, len) };
    decode(raw.m_iCallback, bytes, app)
}

#[repr(C, align(8))]
struct ResultBuffer([MaybeUninit<u8>; 64]);

impl Completion {
    fn expected(&self, create: bool) -> bool {
        if create {
            self.kind == CREATED && self.len == size_of::<s::LobbyCreated_t>()
        } else {
            self.kind == ENTERED && self.len == size_of::<s::LobbyEnter_t>()
        }
    }

    /// The matching SteamAPICallCompleted_t must be the current callback.
    pub(super) fn result(&self, pipe: s::HSteamPipe, create: bool) -> Result<u64, &'static str> {
        if self.handle == 0 || !self.expected(create) || self.len > 64 {
            return Err("STEAM_UNAVAILABLE");
        }
        let mut bytes = ResultBuffer([MaybeUninit::uninit(); 64]);
        let mut failed = false;
        // SAFETY: this method is called only on the dispatch thread for a
        // tracked call. The aligned destination is at least the SDK ABI size.
        let ok = unsafe {
            s::SteamAPI_ManualDispatch_GetAPICallResult(
                pipe,
                self.handle,
                bytes.0.as_mut_ptr().cast(),
                self.len as i32,
                self.kind,
                &mut failed,
            )
        };
        if !ok || failed {
            return Err("STEAM_UNAVAILABLE");
        }
        // SAFETY: the returned structure has the expected type and size.
        unsafe { parse_result(create, bytes.0.as_ptr().cast()) }
    }
}

/// # Safety
/// The pointer must refer to the matching SDK call result. Read the status
/// first, then the ID only on success. Never read enum values or ABI padding
/// as Rust data.
unsafe fn parse_result(create: bool, bytes: *const u8) -> Result<u64, &'static str> {
    const BAD: &str = "STEAM_UNAVAILABLE";
    if create {
        use s::LobbyCreated_t as C;
        let data = bytes.cast::<C>();
        let code = unsafe {
            (&raw const (*data).m_eResult)
                .cast::<i32>()
                .read_unaligned()
        };
        if code != s::EResult::k_EResultOK as i32 {
            return Err(BAD);
        }
        Ok(unsafe { (&raw const (*data).m_ulSteamIDLobby).read_unaligned() })
    } else {
        use s::LobbyEnter_t as C;
        let data = bytes.cast::<C>();
        let code = unsafe { (&raw const (*data).m_EChatRoomEnterResponse).read_unaligned() };
        match code {
            1 => Ok(unsafe { (&raw const (*data).m_ulSteamIDLobby).read_unaligned() }),
            2 => Err("HOST_CLOSED"),
            4 => Err("FULL"),
            6 => Err("BANNED"),
            5 | 15 => Err(BAD),
            _ => Err("NOT_ALLOWED"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn completion_requires_both_expected_kind_and_size() {
        for create in [true, false] {
            let mut r = Completion {
                handle: 1,
                kind: if create { CREATED } else { ENTERED },
                len: if create {
                    size_of::<s::LobbyCreated_t>()
                } else {
                    size_of::<s::LobbyEnter_t>()
                },
            };
            assert!(r.expected(create));
            assert!(!r.expected(!create));
            r.len += 1;
            assert!(!r.expected(create));
        }
    }
    #[test]
    fn read_completion_from_native_abi_and_reject_truncation() {
        use s::SteamAPICallCompleted_t as C;
        let mut bytes = [0u8; size_of::<C>()];
        let index = offset_of!(C, m_hAsyncCall);
        bytes[index..index + 8].copy_from_slice(&1234u64.to_ne_bytes());
        let Some(Notice::Complete(c)) = decode(COMPLETE, &bytes, 480) else {
            panic!()
        };
        assert_eq!(c.handle, 1234);
        for len in 0..bytes.len() {
            assert!(decode(COMPLETE, &bytes[..len], 480).is_none());
        }
    }
    #[test]
    fn enter_does_not_confuse_failure_with_an_approved_lobby() {
        use s::LobbyEnter_t as C;
        let mut bytes = [0u8; size_of::<C>()];
        let offset = offset_of!(C, m_ulSteamIDLobby);
        bytes[offset..offset + 8].copy_from_slice(&4567u64.to_ne_bytes());
        let off = offset_of!(C, m_EChatRoomEnterResponse);
        for (code, expected) in [
            (1u32, Ok(4567)),
            (2, Err("HOST_CLOSED")),
            (4, Err("FULL")),
            (6, Err("BANNED")),
            (3, Err("NOT_ALLOWED")),
            (u32::MAX, Err("NOT_ALLOWED")),
        ] {
            bytes[off..off + 4].copy_from_slice(&code.to_ne_bytes());
            assert_eq!(unsafe { parse_result(false, bytes.as_ptr()) }, expected);
        }
    }
    #[test]
    fn create_checks_result_before_reading_lobby_id() {
        use s::LobbyCreated_t as C;
        let mut bytes = [0u8; size_of::<C>()];
        let index = offset_of!(C, m_ulSteamIDLobby);
        bytes[index..index + 8].copy_from_slice(&1234u64.to_ne_bytes());
        let off = offset_of!(C, m_eResult);
        for (code, expected) in [
            (1i32, Ok(1234)),
            (2, Err("STEAM_UNAVAILABLE")),
            (i32::MAX, Err("STEAM_UNAVAILABLE")),
        ] {
            bytes[off..off + 4].copy_from_slice(&code.to_ne_bytes());
            assert_eq!(unsafe { parse_result(true, bytes.as_ptr()) }, expected);
        }
    }

    #[test]
    fn ignores_foreign_invites() {
        use s::LobbyInvite_t as C;
        let mut bytes = [0u8; size_of::<C>()];
        assert!(decode(INVITE, &bytes, 480).is_none());
        let off = offset_of!(C, m_ulGameID);
        bytes[off..off + 8].copy_from_slice(&480u64.to_ne_bytes());
        assert!(matches!(
            decode(INVITE, &bytes, 480),
            Some(Notice::Invite {
                accepted: false,
                ..
            })
        ));
    }

    #[test]
    fn join_button_is_not_a_passive_invite() {
        use s::GameLobbyJoinRequested_t as C;
        let mut bytes = [0u8; size_of::<C>()];
        let off = offset_of!(C, m_steamIDLobby);
        bytes[off..off + 8].copy_from_slice(&1234u64.to_ne_bytes());
        let off = offset_of!(C, m_steamIDFriend);
        bytes[off..off + 8].copy_from_slice(&9876u64.to_ne_bytes());
        assert!(matches!(
            decode(JOIN, &bytes, 480),
            Some(Notice::Invite {
                sender: 9876,
                lobby: 1234,
                accepted: true
            })
        ));
        assert!(decode(JOIN, &bytes[..5], 480).is_none());
    }

    #[test]
    fn rich_presence_is_a_bounded_invitation() {
        use s::GameRichPresenceJoinRequested_t as C;
        const LOBBY: u64 = 109775241012345678;
        let mut bytes = [0x41; size_of::<C>()];
        let idx = offset_of!(C, m_steamIDFriend);
        bytes[idx..idx + 8].copy_from_slice(&1234u64.to_ne_bytes());
        let call = |bytes: &mut [u8]| {
            let raw = s::CallbackMsg_t {
                m_hSteamUser: 1,
                m_iCallback: RICH,
                m_pubParam: bytes.as_mut_ptr(),
                m_cubParam: bytes.len() as i32,
            };
            unsafe { notice(&raw, 480) }
        };
        assert!(call(&mut bytes).is_none());
        let text = super::super::presence(LOBBY);
        let off = offset_of!(C, m_rgchConnect);
        bytes[off..off + text.len()].copy_from_slice(text.as_bytes());
        bytes[off + text.len()] = 0;
        assert!(matches!(
            call(&mut bytes),
            Some(Notice::Invite {
                sender: 1234,
                accepted: true,
                lobby: LOBBY
            })
        ));
        assert!(call(&mut bytes[..off + text.len()]).is_none());
        bytes[off] = 0xff;
        assert!(call(&mut bytes).is_none());
    }
}
