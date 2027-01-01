//! The rightmost three commands are HTML controls. Tauri 2.12.5 also
//! places a separate native resize HWND above its WebView. Merely filtering
//! the parent's non-client result cannot pass input through that child.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Commands {
    left: i32,
    right: i32,
    bottom: i32,
}

impl Commands {
    fn new(width: i32, height: i32, dpi: u32) -> Option<Self> {
        if width <= 0 || height <= 0 || dpi == 0 { return None; }
        // Matches desktop.css and release.css. The bar stays LTR even for
        // RTL text. Do one rounding for the group, never one per button.
        let scale = |n: i64| ((n * i64::from(dpi) + 48) / 96) as i32;
        let cell = if i64::from(width)*96 <= 648*i64::from(dpi) { 36 } else { 44 };
        Some(Self {
            left: (width - scale(3*cell)).max(0),
            right: width,
            bottom: scale(36).min(height),
        })
    }

    fn owns(self, x: i32, y: i32) -> bool {
        (self.left..self.right).contains(&x) && (0..self.bottom).contains(&y)
    }
}

// WM_NCHITTEST encodes signed screen coordinates (also on a monitor to
// the left of or above the primary display).
fn screen_point(value: isize) -> (i32, i32) {
    (value as i16 as i32, (value >> 16) as i16 as i32)
}

#[cfg(windows)]
mod native {
    use super::*;
    use windows_sys::Win32::{
        Foundation::{HWND, POINT, RECT},
        Graphics::Gdi::{CombineRgn, CreateRectRgn, DeleteObject, GetWindowRgn,
            RectInRegion, ScreenToClient, SetWindowRgn, RGN_DIFF, RGN_ERROR},
        UI::{HiDpi::GetDpiForWindow, WindowsAndMessaging::*},
    };

    fn commands(hwnd: HWND) -> Option<Commands> {
        let mut client = RECT::default();
        // SAFETY: the subclass runs on the owner thread, with a live HWND.
        unsafe {
            if GetClientRect(hwnd, &mut client) == 0 { return None; }
            Commands::new(client.right,client.bottom,GetDpiForWindow(hwnd))
        }
    }

    pub(crate) fn owns_point(hwnd: HWND, value: isize) -> bool {
        let (x,y)=screen_point(value);
        let mut pt=POINT{x,y};
        // SAFETY: pt is local writable storage, in physical screen units.
        if unsafe { ScreenToClient(hwnd,&mut pt) } == 0 { return false; }
        commands(hwnd).is_some_and(|rect| rect.owns(pt.x,pt.y))
    }

    pub(crate) fn duplicate_message(msg: u32, hit: usize) -> bool {
        matches!(msg,WM_NCMOUSEMOVE | WM_NCMOUSEHOVER | WM_NCLBUTTONDOWN |
            WM_NCLBUTTONUP | WM_NCLBUTTONDBLCLK)
            && [HTMINBUTTON, HTMAXBUTTON, HTCLOSE].iter().any(|&code| hit==code as usize)
    }

    pub(crate) fn exclude_buttons(hwnd: HWND) {
        // Tauri places this child at client (0,0), rebuilds its region on
        // WM_SIZE and hides it when maximized. Subtract from its *current*
        // region, never create a new resize border or forward a click.
        // A missing/changed helper or an allocation failure leaves Tauri's
        // own resize handling intact. This code never enumerates other apps.
        unsafe {
            if IsZoomed(hwnd)!=0 || IsIconic(hwnd)!=0 { return; }
            let Some(area)=commands(hwnd) else { return };
            let child=FindWindowExW(hwnd,std::ptr::null_mut(),
                windows_sys::w!("TAURI_DRAG_RESIZE_BORDERS"),
                windows_sys::w!("TAURI_DRAG_RESIZE_WINDOW"));
            if child.is_null() { return; }
            let region=CreateRectRgn(0,0,0,0);
            if region.is_null() { return; }
            let rect=RECT{left:area.left,top:0,right:area.right,bottom:area.bottom};
            if GetWindowRgn(child,region)!=RGN_ERROR && RectInRegion(region,&rect)!=0 {
                let mask=CreateRectRgn(area.left,0,area.right,area.bottom);
                if !mask.is_null() {
                    let clipped=CombineRgn(region,region,mask,RGN_DIFF);
                    DeleteObject(mask);
                    if clipped!=RGN_ERROR && SetWindowRgn(child,region,0)!=0 {
                        // Only a successful SetWindowRgn transfers ownership.
                        return;
                    }
                }
            }
            DeleteObject(region);
        }
    }
}
#[cfg(windows)]
pub(crate) use native::*;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn complete_height_for_three_commands_only() {
        for dpi in [96,120,144,168,192] {
            for logical in [480,648,680,1362,1920] {
                let width=(logical*dpi+48)/96;
                let area=Commands::new(width,800,dpi as u32).unwrap();
                let w=(if logical<=648 {36} else {44})*dpi/96;
                let h=36*dpi/96;
                for x in width-3*w..width {
                    for y in 0..h { assert!(area.owns(x,y)); }
                    assert!(!area.owns(x,-1));
                    assert!(!area.owns(x,h));
                }
                for y in 0..h {
                    assert!(!area.owns(width-3*w-1,y));
                    assert!(!area.owns(width,y));
                }
            }
        }
    }
    #[test]
    fn negative_screen_coordinates_and_extremes() {
        for (x,y) in [(-2000,-12),(-1,0),(0,-1),(1750,-1000),(32767,-32768)] {
            let bits=(x as u16 as isize)|((y as u16 as isize)<<16);
            assert_eq!(screen_point(bits),(x,y));
        }
    }
    #[test]
    fn transition_uses_new_dpi_and_client_width() {
        assert!(Commands::new(0,0,96).is_none());
        assert!(Commands::new(1920,1080,0).is_none());
        for (width,dpi,left,bottom) in [(1362,96,1230,36),(1920,120,1755,45),
            (2043,144,1845,54),(810,144,648,54),(1362,96,1230,36)] {
            assert_eq!(Commands::new(width,768,dpi),
                       Some(Commands{left,right:width,bottom}));
        }
    }
}
