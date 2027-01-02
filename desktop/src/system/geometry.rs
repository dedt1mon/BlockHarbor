// Presets are logical launcher dimensions. Work area and Tauri position
// are physical pixels. Preserve the preference even on a smaller monitor.
pub(super) fn fit(w:u32,h:u32,sw:u32,sh:u32,scale:f64)->Option<(u32,u32,u32,u32)> {
    if sw==0 || sh==0 || !(0.25..=10.).contains(&scale) {return None;}
    if (w,h)!=(0,0) && (!(640..=16384).contains(&w) || !(360..=8640).contains(&h)) {return None;}
    let to_px=|d:f64|(d*scale).round() as u32;
    let mw=to_px(680.).min(sw);
    let mh=to_px(440.).min(sh);
    let (a,b)=if w==0 {
        ((sw as f64/scale-48.).min(1360.), (sh as f64/scale-70.).min(840.))
    } else {(w as f64,h as f64)};
    Some((to_px(a).clamp(mw,sw),to_px(b).clamp(mh,sh),mw,mh))
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn all_presets_fit_at_each_dpi(){
        for d in [1.,1.25,1.5,2.]{
            for (x,y) in [(640,320),(1366,728),(1920,1040),(3840,2060)]{
                for (w,h) in [(0,0),(640,360),(854,480),(1024,768),(1280,720),(1366,768),(1600,900),(1920,1080),(2560,1440),(3440,1440),(3840,2160),(16384,8640)] {
                    let (a,b,u,v)=fit(w,h,x,y,d).unwrap();
                    assert!(u<=a && a<=x && v<=b && b<=y);
                }
            }
        }
        assert_eq!(fit(1280,720,2560,1360,1.25),Some((1600,900,850,550)));
    }
    #[test]fn invalid_inputs(){
        for (x,y) in [(0,720),(1024,0),(640,359),(16385,720),(800,8641)]{
            assert!(fit(x,y,1920,1080,1.).is_none());
        }
    }
}
