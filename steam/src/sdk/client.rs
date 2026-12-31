//! Own the Steam client, its pipe and the manual dispatch lifetime. The worker
//! uses one thread for the entire session, including teardown on startup error.
use super::{net, Peer, Result, APP_ID};
use std::mem::MaybeUninit;
use std::sync::atomic::{AtomicBool, Ordering};
use steamworks_sys as ffi;

pub(super) const OFFLINE: &str = "STEAM_UNAVAILABLE";
static ACTIVE: AtomicBool = AtomicBool::new(false);

pub(super) struct Client {
    pipe: ffi::HSteamPipe,
    user: *mut ffi::ISteamUser,
    pub me: Peer,
}

impl Client {
    pub(super) fn start() -> Result<Self> {
        if ACTIVE.swap(true, Ordering::AcqRel) {
            return Err(OFFLINE.into());
        }
        let mut detail: ffi::SteamErrMsg = [0; 1024];
        // SAFETY: this is the only initializer in this process. Do not call
        // RestartAppIfNecessary or forward diagnostics with machine details.
        if !unsafe { ffi::SteamAPI_IsSteamRunning() }
            || unsafe { ffi::SteamAPI_InitFlat(&mut detail) }
                != ffi::ESteamAPIInitResult::k_ESteamAPIInitResult_OK
        {
            ACTIVE.store(false, Ordering::Release);
            return Err(OFFLINE.into());
        }
        // SAFETY: successful init above owns these interfaces until Drop.
        let mut client = unsafe {
            ffi::SteamAPI_ManualDispatch_Init();
            Self {
                pipe: ffi::SteamAPI_GetHSteamPipe(),
                user: ffi::SteamAPI_SteamUser_v023(),
                me: 0,
            }
        };
        // SAFETY: all pointers are checked before use. From this point any
        // failed validation drops client, including partial initialization.
        unsafe {
            let utils = ffi::SteamAPI_SteamUtils_v010();
            if client.pipe == 0
                || client.user.is_null()
                || utils.is_null()
                || ffi::SteamAPI_ISteamUtils_GetAppID(utils) != APP_ID
                || !ffi::SteamAPI_ISteamUser_BLoggedOn(client.user)
            {
                return Err(OFFLINE.into());
            }
            client.me = ffi::SteamAPI_ISteamUser_GetSteamID(client.user);
        }
        if !net::is_player(client.me) {
            return Err(OFFLINE.into());
        }
        Ok(client)
    }

    pub(super) fn check(&self) -> Result<()> {
        // SAFETY: the interface remains live for this client's lifetime.
        // Tolerate temporary server outages. Stop on client exit/user change.
        unsafe {
            ffi::SteamAPI_ReleaseCurrentThreadMemory();
            if !ffi::SteamAPI_IsSteamRunning()
                || ffi::SteamAPI_ISteamUser_GetSteamID(self.user) != self.me
            {
                return Err(OFFLINE.into());
            }
        }
        Ok(())
    }

    pub(super) fn dispatch(
        &mut self,
        mut callback: impl FnMut(&ffi::CallbackMsg_t, ffi::HSteamPipe) -> Result<()>,
    ) -> Result<()> {
        // SAFETY: this initialized pipe is drained synchronously by one thread.
        unsafe { ffi::SteamAPI_ManualDispatch_RunFrame(self.pipe) }
        // Bound callback processing to leave time for tunnel and IPC traffic.
        for _ in 0..256 {
            let mut slot = MaybeUninit::uninit();
            // SAFETY: write one CallbackMsg_t and only read it on success.
            let msg = unsafe {
                if !ffi::SteamAPI_ManualDispatch_GetNextCallback(self.pipe, slot.as_mut_ptr()) {
                    break;
                }
                slot.assume_init()
            };
            let _release = Callback(self.pipe);
            if msg.m_iCallback == ffi::SteamShutdown_t_k_iCallback as i32
                || msg.m_cubParam < 0
                || (msg.m_cubParam != 0 && msg.m_pubParam.is_null())
            {
                return Err(OFFLINE.into());
            }
            callback(&msg, self.pipe)?;
        }
        Ok(())
    }
}

struct Callback(ffi::HSteamPipe);
impl Drop for Callback {
    fn drop(&mut self) {
        // SAFETY: own precisely one successful GetNextCallback result, freed
        // before any further fetch, including on early return or unwind.
        unsafe { ffi::SteamAPI_ManualDispatch_FreeLastCallback(self.0) }
    }
}

impl Drop for Client {
    fn drop(&mut self) {
        // SAFETY: single owner. All sockets and the lobby have already closed.
        unsafe { ffi::SteamAPI_Shutdown() }
        ACTIVE.store(false, Ordering::Release);
    }
}
