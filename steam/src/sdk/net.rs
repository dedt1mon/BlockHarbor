//! SteamNetworkingSockets v012. One reliable ordered message is one tunnel
//! frame. The SDK owns every receive buffer, including a rejected message.
use bh_tunnel::MAX_FRAME;
use ffi::{EResult::*, ESteamNetworkingConfigValue::*, ESteamNetworkingConnectionState::*};
use std::mem::MaybeUninit;
use std::ptr;
use steamworks_sys as ffi;

type Result<T> = std::result::Result<T, &'static str>;
const MAX_PENDING: usize = 256 * 1024;
const TRANSPORT: &str = "DISCONNECTED";
const INVALID: &str = "PROTO_MISMATCH";

fn setting(key: ffi::ESteamNetworkingConfigValue, value: i32) -> ffi::SteamNetworkingConfigValue_t {
    ffi::SteamNetworkingConfigValue_t {
        m_eValue: key,
        m_eDataType: ffi::ESteamNetworkingConfigDataType::k_ESteamNetworkingConfig_Int32,
        m_val: ffi::SteamNetworkingConfigValue_t__bindgen_ty_1 { m_int32: value },
    }
}

// Applies at creation time, before any address exchange. Options on a
// listen socket are inherited by the incoming P2P connections.
fn options() -> [ffi::SteamNetworkingConfigValue_t; 7] {
    [
        setting(
            k_ESteamNetworkingConfig_RecvMaxMessageSize,
            MAX_FRAME as i32,
        ),
        setting(k_ESteamNetworkingConfig_RecvBufferSize, 2 * 1024 * 1024),
        setting(k_ESteamNetworkingConfig_RecvBufferMessages, 2048),
        setting(k_ESteamNetworkingConfig_SendBufferSize, 512 * 1024),
        // Allow initial chunks to drain above the SDK's legacy 256 KiB/s
        // ceiling. Keep congestion control, relay encryption, per-link TCP
        // credit and our queue budget. No minimum bandwidth is forced.
        setting(k_ESteamNetworkingConfig_SendRateMax, 2 * 1024 * 1024),
        setting(k_ESteamNetworkingConfig_Unencrypted, 0),
        setting(
            k_ESteamNetworkingConfig_P2P_Transport_ICE_Enable,
            ffi::k_nSteamNetworkingConfig_P2P_Transport_ICE_Enable_Disable,
        ),
    ]
}

pub(super) fn peer(identity: ffi::SteamNetworkingIdentity) -> Option<u64> {
    let kind = identity.m_eType;
    if kind != ffi::ESteamNetworkingIdentityType::k_ESteamNetworkingIdentityType_SteamID
        || identity.m_cbSize != 8
    {
        return None;
    }
    // SAFETY: SteamNetworkingIdentity's discriminant and size select this member.
    let id = unsafe { identity.__bindgen_anon_1.m_steamID64 };
    is_player(id).then_some(id)
}

pub(super) fn is_player(id: u64) -> bool {
    // Public universe, individual account, nonzero account number.
    id >> 56 == 1 && (id >> 52) & 15 == 1 && id as u32 != 0
}

pub(super) fn secure(flags: i32) -> bool {
    flags
        & (ffi::k_nSteamNetworkConnectionInfoFlags_Unauthenticated
            | ffi::k_nSteamNetworkConnectionInfoFlags_Unencrypted)
        == 0
}

fn within_budget(pending: i32, len: usize) -> bool {
    (1..=MAX_FRAME).contains(&len)
        && usize::try_from(pending).is_ok_and(|bytes| bytes <= MAX_PENDING - len)
}

fn outgoing(id: u64) -> ffi::SteamNetworkingIdentity {
    let mut storage = ffi::SteamNetworkingIdentity__bindgen_ty_2 {
        m_reserved: [0; 32],
    };
    storage.m_steamID64 = id;
    ffi::SteamNetworkingIdentity {
        m_eType: ffi::ESteamNetworkingIdentityType::k_ESteamNetworkingIdentityType_SteamID,
        m_cbSize: 8,
        __bindgen_anon_1: storage,
    }
}

struct Message(*mut ffi::SteamNetworkingMessage_t);
impl Drop for Message {
    fn drop(&mut self) {
        // SAFETY: constructed once per non-null pointer returned by
        // ReceiveMessagesOnConnection, no other code releases this buffer.
        unsafe { ffi::SteamAPI_SteamNetworkingMessage_t_Release(self.0) }
    }
}

fn message_valid(connection: u32, actual: u32, len: i32, flags: i32) -> bool {
    actual == connection
        && (1..=MAX_FRAME as i32).contains(&len)
        && flags & ffi::k_nSteamNetworkingSend_Reliable != 0
}

pub(super) struct Net(*mut ffi::ISteamNetworkingSockets);
impl Net {
    // SAFETY: caller keeps Steam initialized on this thread until dropping Net.
    pub(super) unsafe fn new() -> Result<Self> {
        let sockets = unsafe { ffi::SteamAPI_SteamNetworkingSockets_SteamAPI_v012() };
        let utils = unsafe { ffi::SteamAPI_SteamNetworkingUtils_SteamAPI_v004() };
        if sockets.is_null() || utils.is_null() {
            return Err("STEAM_UNAVAILABLE");
        }
        // No peer IP exchange. Apply to the isolated helper globally before
        // creating any endpoints, as well as explicitly on every socket.
        // SAFETY: utils belongs to this live Steam client.
        if !unsafe {
            ffi::SteamAPI_ISteamNetworkingUtils_SetGlobalConfigValueInt32(
                utils,
                k_ESteamNetworkingConfig_P2P_Transport_ICE_Enable,
                ffi::k_nSteamNetworkingConfig_P2P_Transport_ICE_Enable_Disable,
            )
        } {
            return Err("RELAY_UNAVAILABLE");
        }
        // SAFETY: current Steam session owns this verified interface.
        unsafe {
            ffi::SteamAPI_ISteamNetworkingUtils_InitRelayNetworkAccess(utils);
        }
        Ok(Self(sockets))
    }
    pub(super) fn listen(&self, port: i32) -> Result<u32> {
        let config = options();
        // SAFETY: config is a live contiguous array for the synchronous call.
        let handle = unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_CreateListenSocketP2P(
                self.0,
                port,
                config.len() as i32,
                config.as_ptr(),
            )
        };
        if handle == ffi::k_HSteamListenSocket_Invalid {
            Err(TRANSPORT)
        } else {
            Ok(handle)
        }
    }
    pub(super) fn connect(&self, id: u64, port: i32) -> Result<u32> {
        if !is_player(id) {
            return Err("NOT_ALLOWED");
        }
        let config = options();
        let remote = outgoing(id);
        // SAFETY: SteamID identity and settings are copied by ConnectP2P.
        let handle = unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_ConnectP2P(
                self.0,
                &remote,
                port,
                config.len() as i32,
                config.as_ptr(),
            )
        };
        if handle == ffi::k_HSteamNetConnection_Invalid {
            Err(TRANSPORT)
        } else {
            Ok(handle)
        }
    }
    pub(super) fn accept(&self, conn: u32) -> Result<()> {
        // SAFETY: SDK handles can become stale, in which case Steam returns an error.
        let result =
            unsafe { ffi::SteamAPI_ISteamNetworkingSockets_AcceptConnection(self.0, conn) };
        if result == k_EResultOK {
            Ok(())
        } else {
            Err(TRANSPORT)
        }
    }
    pub(super) fn close(&self, conn: u32, reason: i32) {
        // Never keep delivering queued game data after a kick or a ban.
        // The numeric reason is carried by Steam itself, outside our stream.
        // SAFETY: no debug text or user-controlled strings are passed to Steam.
        unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_CloseConnection(
                self.0,
                conn,
                reason,
                ptr::null(),
                false,
            );
        }
    }
    pub(super) fn close_listener(&self, listener: u32) {
        // SAFETY: listener is the handle previously returned by CreateListenSocketP2P.
        unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_CloseListenSocket(self.0, listener);
        }
    }
    pub(super) fn info(&self, conn: u32) -> Option<ffi::SteamNetConnectionInfo_t> {
        let mut info = MaybeUninit::uninit();
        // SAFETY: only use output initialized by the successful SDK call.
        unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_GetConnectionInfo(self.0, conn, info.as_mut_ptr())
                .then(|| info.assume_init())
        }
    }
    pub(super) fn status(&self, conn: u32) -> Option<ffi::SteamNetConnectionRealTimeStatus_t> {
        let mut stats = MaybeUninit::uninit();
        // SAFETY: lane count is zero, output is read only on success.
        unsafe {
            (ffi::SteamAPI_ISteamNetworkingSockets_GetConnectionRealTimeStatus(
                self.0,
                conn,
                stats.as_mut_ptr(),
                0,
                ptr::null_mut(),
            ) == k_EResultOK)
                .then(|| stats.assume_init())
        }
    }
    pub(super) fn send(&self, conn: u32, data: &[u8]) -> Result<bool> {
        if data.is_empty() || data.len() > MAX_FRAME {
            return Err(INVALID);
        }
        let status = self.status(conn).ok_or(TRANSPORT)?;
        if status.m_eState != k_ESteamNetworkingConnectionState_Connected {
            return Err(TRANSPORT);
        }
        if !within_budget(status.m_cbPendingReliable, data.len()) {
            return Ok(false);
        }
        // SAFETY: packet size fits u32 and the API synchronously copies the slice.
        let result = unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_SendMessageToConnection(
                self.0,
                conn,
                data.as_ptr().cast(),
                data.len() as u32,
                ffi::k_nSteamNetworkingSend_ReliableNoNagle,
                ptr::null_mut(),
            )
        };
        match result {
            k_EResultOK => Ok(true),
            k_EResultLimitExceeded | k_EResultBusy => Ok(false),
            _ => Err(TRANSPORT),
        }
    }
    pub(super) fn recv(&self, conn: u32) -> Result<Option<Vec<u8>>> {
        let mut raw = ptr::null_mut();
        // SAFETY: exactly one pointer slot is writable.
        let count = unsafe {
            ffi::SteamAPI_ISteamNetworkingSockets_ReceiveMessagesOnConnection(
                self.0, conn, &mut raw, 1,
            )
        };
        if count == 0 {
            return Ok(None);
        }
        if count != 1 || raw.is_null() {
            return Err(TRANSPORT);
        }
        let guard = Message(raw);
        // SAFETY: received pointer is owned by guard. SDK never mutates the
        // message while the application is reading it.
        let msg = unsafe { &*guard.0 };
        if !message_valid(conn, msg.m_conn, msg.m_cbSize, msg.m_nFlags) || msg.m_pData.is_null() {
            return Err(INVALID);
        }
        // SAFETY: the SDK payload is readable up to m_cbSize until Release.
        let data =
            unsafe { std::slice::from_raw_parts(msg.m_pData.cast::<u8>(), msg.m_cbSize as usize) };
        Ok(Some(data.to_vec()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const PLAYER: u64 = 0x0110_0001_0000_0001;

    #[test]
    fn only_public_steam_player_identities_are_usable() {
        assert_eq!(peer(outgoing(PLAYER)), Some(PLAYER));
        for id in [0, PLAYER - 1, 0x0180_0001_0000_0001, 0x0210_0001_0000_0001] {
            assert_eq!(peer(outgoing(id)), None);
        }
        let mut malformed = outgoing(PLAYER);
        malformed.m_cbSize = 4;
        assert_eq!(peer(malformed), None);
        malformed = outgoing(PLAYER);
        malformed.m_eType =
            ffi::ESteamNetworkingIdentityType::k_ESteamNetworkingIdentityType_IPAddress;
        assert_eq!(peer(malformed), None);
    }

    #[test]
    fn sockets_disable_ice_and_unencrypted_traffic() {
        let config = options();
        let value = |key| {
            let item = config.iter().find(|x| x.m_eValue == key).unwrap();
            assert!(
                item.m_eDataType
                    == ffi::ESteamNetworkingConfigDataType::k_ESteamNetworkingConfig_Int32
            );
            // SAFETY: discriminant selects the Int32 option.
            unsafe { item.m_val.m_int32 }
        };
        assert_eq!(value(k_ESteamNetworkingConfig_P2P_Transport_ICE_Enable), 0);
        assert_eq!(value(k_ESteamNetworkingConfig_Unencrypted), 0);
        assert_eq!(value(k_ESteamNetworkingConfig_SendRateMax), 2 * 1024 * 1024);
        assert!(!config
            .iter()
            .any(|s| s.m_eValue == k_ESteamNetworkingConfig_SendRateMin));
        assert_eq!(
            value(k_ESteamNetworkingConfig_RecvMaxMessageSize),
            MAX_FRAME as i32
        );
        assert!(secure(ffi::k_nSteamNetworkConnectionInfoFlags_Relayed));
        assert!(!secure(ffi::k_nSteamNetworkConnectionInfoFlags_Unencrypted));
        assert!(!secure(
            ffi::k_nSteamNetworkConnectionInfoFlags_Unauthenticated
        ));
    }

    #[test]
    fn congestion_never_spends_more_than_pending_budget() {
        let full = (MAX_PENDING - MAX_FRAME) as i32;
        assert!(within_budget(full, MAX_FRAME));
        assert!(!within_budget(full + 1, MAX_FRAME));
        assert!(within_budget(full + 1, MAX_FRAME - 1));
        assert!(!within_budget(-1, 1));
        assert!(!within_budget(i32::MAX, 1));
        for n in [0, MAX_FRAME + 1, usize::MAX] {
            assert!(!within_budget(0, n));
        }
    }

    #[test]
    fn receive_requires_matching_handle_reliability_and_length() {
        let reliable = ffi::k_nSteamNetworkingSend_Reliable;
        assert!(message_valid(4, 4, MAX_FRAME as i32, reliable));
        assert!(!message_valid(4, 5, MAX_FRAME as i32, reliable));
        assert!(!message_valid(4, 4, 1, 0));
        for n in [0, -1, MAX_FRAME as i32 + 1, i32::MAX] {
            assert!(!message_valid(4, 4, n, reliable));
        }
    }
}
