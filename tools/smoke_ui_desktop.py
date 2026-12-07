"""Classic desktop layout, real scrolling, custom colors and launcher actions.

Loads production UI against a deterministic local API fixture. The native frame
and filesystem actions are represented by their real HTTP contracts; their OS
implementations have separate unit and Windows release checks. The classic
browser shell is primary; the native custom-caption fallback is checked too.
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import math
from pathlib import Path
import shutil
import sys
import traceback

from PIL import Image

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui

MARKER = "a" * 24
DISPLAY_CASES = ((1280, 720, 1), (1366, 768, 1.25), (1920, 1080, 1.5), (1280, 720, 2))


class DesktopAPI(FixtureAPI):
    def __init__(self, *, native=False):
        super().__init__()
        self.preferences.update(themeColor="#1b2739", surfaceColor="#263649", accentColor="#edbe5c", textColor="#e4edf7")
        self.native = native
        self.empty = False
        self.uninstall_available = False
        self.skin_sharing = {"state": "local", "message": "", "canPlay": True, "recoverySaved": False}
        self.racing_notification = False
        self.images = super().feature("experienceGallery")["images"]

    def state(self):
        data = super().state()
        if self.empty:
            data.update(profiles=[], active=None)
        data["uninstall"]["available"] = self.uninstall_available
        data["skinSharing"] = dict(self.skin_sharing)
        return data

    def feature(self, action):
        if action == "experienceGallery":
            return {"images": copy.deepcopy(self.images), "trash": [], "total": len(self.images), "limit": 120}
        return super().feature(action)

    def action(self, data):
        if data["action"] == "fitWindow":
            result = super().action(data)
            return {**result, "customChrome": self.native}
        if data["action"] == "windowControl" and data["command"] == "state":
            assert self.native and data["marker"] == MARKER
            self.actions.append(copy.deepcopy(data))
            return {"ok": True, "maximized": self.window_maximized}
        if data["action"] == "uninstallLauncher":
            assert self.uninstall_available
            self.actions.append(copy.deepcopy(data))
            return {"ok": True, "closing": True, "message": "Открываем мастер удаления…"}
        if data["action"] == "experienceDeleteScreenshots":
            self.actions.append(copy.deepcopy(data))
            assert data["id"] == self.profile["id"]
            for selected in data["images"]:
                assert any(image["name"] == selected["name"] and image["token"] == selected["token"] for image in self.images)
            removed = {row["name"] for row in data["images"]}
            self.images = [row for row in self.images if row["name"] not in removed]
            return {"ok": True, "deleted": len(removed), "message": "Скриншоты удалены."}
        return super().action(data)


def navigate(page, destination, selector):
    page.locator('aside [data-view="' + destination + '"]').click()
    page.locator(selector).first.wait_for()
    settle(page)


def check_shell(page, native):
    wait_for_ui(page, "typeof DesktopUI === 'object'")
    if native:
        page.locator("#windowBar").wait_for(state="visible")
        assert page.locator(".header-downloads").is_hidden()
    else:
        assert page.locator("#windowBar").is_hidden(), "Classic shell displayed a second titlebar"
        assert page.locator(".header-downloads").is_visible(), "Classic shell lost its Downloads button"
    assert page.locator("body").evaluate("el => el.classList.contains('native-window')") == native


def full_width_surface(page, selector):
    bounds = page.locator(selector).evaluate("""el => {
      const r=el.getBoundingClientRect(),p=el.parentElement.getBoundingClientRect();
      return {left:r.left,right:r.right,width:r.width,parentLeft:p.left,parentRight:p.right,parentWidth:p.width};
    }""")
    assert abs(bounds["left"] - bounds["parentLeft"]) <= 1 and abs(bounds["right"] - bounds["parentRight"]) <= 1, bounds
    return bounds


def check_appearance_layout(page):
    """Measure the actual controls, including wrapped labels and equal button rows."""
    layout = page.locator(".appearance-settings").evaluate("""panel => {
      const rect = el => {const r=el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
      const style=getComputedStyle(panel),box=rect(panel),motion=panel.querySelector('.appearance-motion');
      const elements=selector=>[...panel.querySelectorAll(selector)].map(rect);
      return {viewport:innerWidth,content:{left:box.left+parseFloat(style.borderLeftWidth)+parseFloat(style.paddingLeft),right:box.right-parseFloat(style.borderRightWidth)-parseFloat(style.paddingRight)},
        colors:elements('.appearance-colors > fieldset'),keys:[...panel.querySelectorAll('[data-color-picker]')].map(el=>el.dataset.colorPicker),
        options:elements('.appearance-options > label'),scale:rect(panel.querySelector('#uiScale')),
        motion:{label:rect(motion),input:rect(motion.querySelector('input')),text:rect(motion.querySelector('span'))},
        actions:rect(panel.querySelector('.appearance-actions')),buttons:elements('.appearance-actions > button:not([hidden])'),
        status:{...rect(panel.querySelector('[data-appearance-save-status]')),hidden:panel.querySelector('[data-appearance-save-status]').hidden,
          text:panel.querySelector('[data-appearance-save-status]').textContent}};
    }""")
    assert layout["keys"] == ["themeColor", "surfaceColor", "accentColor", "textColor"]
    columns = 1 if layout["viewport"] <= 480 else 2
    for group in (layout["colors"], layout["options"]):
        for index, item in enumerate(group):
            assert item["width"] > 0 and item["height"] > 0, layout
            assert item["left"] >= layout["content"]["left"] - 1 and item["right"] <= layout["content"]["right"] + 1, layout
            if index % columns:
                previous = group[index - 1]
                assert item["left"] > previous["right"] and abs(item["bottom"] - previous["bottom"]) <= 1, layout
            elif index >= columns:
                assert item["top"] >= group[index - columns]["bottom"], layout
        if columns == 2:
            assert abs(group[0]["width"] - group[1]["width"]) <= 1, layout
    if columns == 2:
        assert abs(layout["colors"][0]["top"] - layout["colors"][1]["top"]) <= 1, layout
        assert abs(layout["colors"][2]["top"] - layout["colors"][3]["top"]) <= 1, layout
        assert abs(layout["colors"][0]["left"] - layout["colors"][2]["left"]) <= 1, layout
        assert layout["motion"]["label"]["left"] > layout["scale"]["right"], layout
    motion = layout["motion"]
    assert motion["input"]["right"] < motion["text"]["left"], layout
    for item in (motion["input"], motion["text"]):
        assert item["left"] >= motion["label"]["left"] - 1 and item["right"] <= motion["label"]["right"] + 1, layout
        assert item["top"] >= motion["label"]["top"] - 1 and item["bottom"] <= motion["label"]["bottom"] + 1, layout
    # Reset fills the row. Successful autosave leaves no idle status note.
    buttons, actions, status = layout["buttons"], layout["actions"], layout["status"]
    assert len(buttons) == 1, layout
    assert abs(actions["left"] - layout["content"]["left"]) <= 1 and abs(actions["right"] - layout["content"]["right"]) <= 1, layout
    assert abs(buttons[0]["left"] - actions["left"]) <= 1, layout
    assert abs(buttons[0]["width"] - actions["width"]) <= 1, layout
    assert status["hidden"] and status["width"] == status["height"] == 0 and status["text"] == "", layout
    return {"columns": columns, **layout}


def check_live_layout(page, api, output, label):
    """Use trusted wheel input and resize the same Settings document both ways."""
    navigate(page, "settings", ".appearance-settings")
    original = dict(page.viewport_size)
    document_start = page.evaluate("performance.timeOrigin")
    observations, wheel_checks = [], 0

    def metrics():
        return page.locator("main").evaluate("""el => {
          const r=el.getBoundingClientRect(),a=document.querySelector('aside');
          return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height,
            scrollTop:el.scrollTop,scrollHeight:el.scrollHeight,clientHeight:el.clientHeight,
            asideRight:a.getBoundingClientRect().right,asideScroll:a.scrollTop,windowScroll:scrollY,
            columns:getComputedStyle(document.querySelector('.settings-grid')).gridTemplateColumns.split(' ').length};
        }""")

    def wheel(delta):
        bounds = metrics()
        expected = max(0, min(bounds["scrollHeight"] - bounds["clientHeight"], bounds["scrollTop"] + delta))
        # The main padding contains no select/number field that can consume a wheel.
        page.mouse.move(bounds["left"] + 7, bounds["top"] + bounds["height"] * .6)
        page.mouse.wheel(0, delta)
        wait_for_ui(page, "expected => Math.abs(document.querySelector('main').scrollTop-expected) <= 2", arg=expected)

    def top():
        current = metrics()
        if current["scrollTop"] > 1:
            wheel(-current["scrollHeight"] - current["clientHeight"])
            wait_for_ui(page, "document.querySelector('main').scrollTop <= 1")

    def reach(selector):
        target = page.locator(selector)
        bounds = target.evaluate("""el => {
          const r=el.getBoundingClientRect(),m=document.querySelector('main').getBoundingClientRect();
          return {top:r.top,bottom:r.bottom,mainTop:m.top,mainBottom:m.bottom};
        }""")
        if bounds["top"] < bounds["mainTop"]:
            wheel(bounds["top"] - bounds["mainTop"] - 12)
        elif bounds["bottom"] > bounds["mainBottom"]:
            wheel(bounds["bottom"] - bounds["mainBottom"] + 12)
        wait_for_ui(page, """selector => {
          const el=document.querySelector(selector),r=el.getBoundingClientRect(),m=document.querySelector('main').getBoundingClientRect();
          return r.top >= m.top && r.bottom <= m.bottom && r.left >= m.left && r.right <= m.right;
        }""", arg=selector)
        assert target.is_enabled()
        assert target.evaluate("""el => {
          const r=el.getBoundingClientRect();
          const target=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
          return target === el || el.contains(target);
        }"""), "A bottom Settings control cannot receive input: " + selector

    previous_size = None
    for name, size in (("initial", original), ("small", {"width": 640, "height": 360}), ("compact", {"width": 360, "height": 720}),
                       ("expanded", {"width": 1440, "height": 900}), ("restored", original)):
        if size == previous_size:
            continue
        if page.viewport_size != size:
            page.set_viewport_size(size)
        wait_for_ui(page, "([w,h]) => innerWidth === w && innerHeight === h", arg=[size["width"], size["height"]])
        settle(page)
        check_shell(page, api.native)
        top()
        before = metrics()
        assert abs(before["top"] - (36 if api.native else 0)) <= 1, before
        assert abs(before["bottom"] - size["height"]) <= 1 and abs(before["right"] - size["width"]) <= 1, before
        assert abs(before["asideRight"] - before["left"]) <= 1 and before["windowScroll"] == 0, before
        if size["width"] == 640:
            assert before["columns"] == 1, before
        if size["width"] == 1440:
            assert before["columns"] == 2, before
        before["appearance"] = check_appearance_layout(page)
        geometry(page)
        maximum = before["scrollHeight"] - before["clientHeight"]
        after = None
        if maximum > 30:
            wheel(min(360, maximum))
            wait_for_ui(page, "document.querySelector('main').scrollTop > 20")
            after = metrics()
            assert after["asideScroll"] == before["asideScroll"] and after["windowScroll"] == 0, after
            wheel(after["scrollHeight"] + after["clientHeight"])
            wait_for_ui(page, """() => {
              const el=document.querySelector('main');return el.scrollTop >= el.scrollHeight-el.clientHeight-1;
            }""")
            wheel_checks += 1
        # No locator.click/scroll_into_view: both controls must be reached by wheel.
        reach('#skinSharingEnabled')
        reach('[data-experience="resetPreferences"]')
        if name in {"small", "expanded"}:
            page.screenshot(path=str(output / (label + "-settings-" + name + ".png")))
        top()
        observations.append({"step": name, "viewport": size, "before": before, "afterWheel": after,
                             "bottomControlsReachable": True, "returnedToTop": metrics()["scrollTop"] <= 1})
        previous_size = size
    assert wheel_checks >= 1, "Settings never exercised actual wheel scrolling"
    assert page.evaluate("performance.timeOrigin") == document_start, "Layout checks reloaded the document"
    return {"sameDocument": True, "wheelChecks": wheel_checks, "steps": observations}


def wait_for_accent_actions(page, controls=(("deletion", '[data-act="uninstallLauncher"]'),)):
    # Live dragging updates the chosen HEX before the browser commits the next
    # painted frame. Even reduced motion retains a .01ms CSS transition. Wait
    # for the exact current target, including hover, without accepting an old
    # drag point or replacing the application's animation settings.
    try:
        wait_for_ui(page, """controls => {
          const tokenColor=key=>{const hex=document.documentElement.style.getPropertyValue(key).trim();
            return 'rgb('+[1,3,5].map(offset=>parseInt(hex.slice(offset,offset+2),16)).join(', ')+')';};
          return controls.every(([name,selector])=>{
            const el=document.querySelector(selector); if(!el)return false;
            const style=getComputedStyle(el), hovered=el.matches(':hover')&&!el.disabled;
            const destructive=name==='deletion';
            return style.backgroundColor===tokenColor(destructive?(hovered?'--delete-hover':'--delete-fill'):(hovered?'--accent-hover':'--accent-fill')) && style.color===tokenColor(destructive?'--delete-ink':'--ink');
          });
        }""", arg=controls, timeout=3000)
    except Exception as error:
        observed = page.evaluate("""controls => {
          const root=document.documentElement.style;
          return {tokens:Object.fromEntries(['--accent-fill','--accent-hover','--ink','--delete-fill','--delete-hover','--delete-ink'].map(key=>[key,root.getPropertyValue(key)])),
            controls:controls.map(([name,selector])=>{
              const el=document.querySelector(selector); if(!el)return {selector,missing:true};
              const style=getComputedStyle(el);
              return {selector,background:style.backgroundColor,color:style.color,hovered:el.matches(':hover'),disabled:el.disabled,
                transitionProperty:style.transitionProperty,transitionDuration:style.transitionDuration,
                animations:el.getAnimations().map(a=>({state:a.playState,time:a.currentTime,progress:a.effect?.getComputedTiming().progress}))};
            })};
        }""", controls)
        raise AssertionError("Accent preview did not reach its exact target: " + json.dumps(observed, ensure_ascii=False)) from error


def colors_and_contrast(page):
    wait_for_accent_actions(page)
    result = page.evaluate("""() => {
      const read = (selector, backgroundSelector = selector) => {
        const style = getComputedStyle(document.querySelector(selector));
        const surface = getComputedStyle(document.querySelector(backgroundSelector));
        return {text: style.color, background: surface.backgroundColor, border: style.borderTopColor};
      };
      const luminance = value => {
        const parts = value.match(/[\\d.]+/g).slice(0, 3).map(Number).map(v => v / 255);
        const linear = parts.map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
        return .2126 * linear[0] + .7152 * linear[1] + .0722 * linear[2];
      };
      const contrast = pair => {
        const a = luminance(pair.text), b = luminance(pair.background);
        return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
      };
      const result = {theme: document.documentElement.dataset.theme, accent: document.documentElement.dataset.accent,
        body: read('body'), panel: read('.appearance-settings'), field: read('#uiScale'),
        heading: read('.appearance-settings > h3', '.appearance-settings'),
        neutral: read('[data-experience="resetPreferences"]'),
        deletion: read('[data-act="uninstallLauncher"]')};
      result.contrast = Object.fromEntries(['body', 'panel', 'field', 'heading', 'neutral', 'deletion'].map(key => [key, contrast(result[key])]));
      const tokenColor = key => {
        const hex=document.documentElement.style.getPropertyValue(key).trim();
        if (!/^#[0-9a-f]{6}$/i.test(hex)) throw Error('Expected resolved color token: '+key+'='+hex);
        return 'rgb('+[1,3,5].map(offset=>parseInt(hex.slice(offset,offset+2),16)).join(', ')+')';
      };
      result.accentActions={};
      for (const [name, selector] of [['deletion','[data-act="uninstallLauncher"]']]) {
        const el=document.querySelector(selector), hovered=el.matches(':hover')&&!el.disabled;
        const expected=tokenColor(name==='deletion'?(hovered?'--delete-hover':'--delete-fill'):(hovered?'--accent-hover':'--accent-fill'));
        const ink=tokenColor(name==='deletion'?'--delete-ink':'--ink');
        result.accentActions[name]={hovered,expected,actual:result[name].background};
        if (result[name].background!==expected || result[name].text!==ink)
          throw Error('Action does not follow its accent state: '+JSON.stringify(result.accentActions[name]));
      }
      return result;
    }""")
    result["logo"] = check_accent_logo(page, "aside .brand-mark", "aside")
    return result


def check_primary_palette_action(page):
    """Measure the actual Play button, outside Settings and any open picker."""
    assert page.locator('[data-color-popover]:visible').count() == 0
    selector = '[data-act="play"]'
    navigate(page, "home", selector)
    button = page.locator(selector)
    assert button.is_enabled() and button.is_visible()
    button.scroll_into_view_if_needed()
    page.mouse.move(5, 5)
    assert not button.evaluate("el => el.matches(':hover')")
    wait_for_accent_actions(page, (("primary", selector),))
    normal = readable_surface(page, selector)
    button.hover()
    assert button.evaluate("el => el.matches(':hover')")
    wait_for_accent_actions(page, (("primary", selector),))
    hovered = readable_surface(page, selector)
    navigate(page, "settings", ".appearance-color")
    return {"selector": selector, "normal": normal, "hovered": hovered, "actualPlayButton": True}


def check_accent_logo(page, selector, surface):
    # There are two cubes. The native caption is intentionally hidden in the
    # classic shell, so its unpainted SVG must not stand in for the sidebar.
    # Reduced motion still sets a .01ms transition on every descendant. A
    # picker drag can update the root token before the SVG's next paint, just
    # like the swatch below. Require the exact current target within a bound;
    # a persistently wrong logo must still fail all the original assertions.
    wait_for_ui(page, """selector => {
      const el=document.querySelector(selector),face=el?.querySelector('.brand-face-left');
      const hex=document.documentElement.style.getPropertyValue('--brand-left').trim();
      if(!face || !/^#[0-9a-f]{6}$/i.test(hex))return false;
      const expected='rgb('+[1,3,5].map(offset=>parseInt(hex.slice(offset,offset+2),16)).join(', ')+')';
      return getComputedStyle(face).fill===expected;
    }""", arg=selector, timeout=3000)
    result = page.locator(selector).evaluate("""(el, surface) => {
      const face=getComputedStyle(el.querySelector('.brand-face-left'));
      const background=getComputedStyle(document.querySelector(surface)).backgroundColor;
      const hex=document.documentElement.style.getPropertyValue('--brand-left').trim();
      const expected='rgb('+[1,3,5].map(offset=>parseInt(hex.slice(offset,offset+2),16)).join(', ')+')';
      const luminance=value=>{const linear=value.match(/[\\d.]+/g).slice(0,3).map(Number).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
        return .2126*linear[0]+.7152*linear[1]+.0722*linear[2];};
      const a=luminance(face.fill), b=luminance(background), rect=el.getBoundingClientRect();
      return {face:face.fill,expected,stroke:face.stroke,background,imageRendering:getComputedStyle(el).imageRendering,
        visible:rect.width>0&&rect.height>0&&getComputedStyle(el).visibility==='visible',
        contrast:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
    }""", surface)
    assert result["visible"], (selector, result)
    assert result["face"] == result["expected"], (selector, result)
    assert result["stroke"] == "none" and result["imageRendering"] == "auto", (selector, result)
    return result


def check_logo_seams(page):
    """Rasterize production SVG at display sizes; test joins and edge coverage."""
    return page.locator("aside .brand-mark").evaluate("""async el => {
      const points=[[24,2],[45,14],[45,34],[24,46],[3,34],[3,14]], results=[];
      const faceSelector='.brand-face-left,.brand-face-right,.brand-face-top';
      const faces=[...el.querySelectorAll(faceSelector)].map(path=>getComputedStyle(path).fill);
      const rasterize=async svg=>{
        const size=Number(svg.getAttribute('width')),image=new Image();
        const loaded=new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=()=>reject(Error('Cannot render logo SVG'));});
        image.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(svg));
        await loaded;
        const canvas=document.createElement('canvas');canvas.width=size;canvas.height=size;
        const context=canvas.getContext('2d');context.drawImage(image,0,0,size,size);
        return context.getImageData(0,0,size,size).data;
      };
      for(const size of [32,40,50,60,80]) {
        const svg=el.cloneNode(true);
        svg.setAttribute('width',size);svg.setAttribute('height',size);
        // Keep the silhouette's local pattern reference. A computed fill URL
        // would point back at the page instead of this standalone SVG image.
        svg.querySelectorAll(faceSelector).forEach((path,i)=>{path.setAttribute('fill',faces[i]);path.setAttribute('stroke','none');});
        const silhouette=svg.cloneNode(false),shape=svg.querySelector('.brand-silhouette').cloneNode(true);
        shape.setAttribute('fill','#000000');silhouette.append(shape);
        const rgba=await rasterize(svg),coverage=await rasterize(silhouette);
        let samples=0,minimum=255,edgeDeviation=0;
        for(let y=0;y<size;y++)for(let x=0;x<size;x++) {
          const alpha=rgba[(y*size+x)*4+3],expectedAlpha=coverage[(y*size+x)*4+3];
          edgeDeviation=Math.max(edgeDeviation,Math.abs(alpha-expectedAlpha));
          if(Math.abs(alpha-expectedAlpha)>1)throw Error('Repeated logo edge coverage at '+JSON.stringify({size,x,y,alpha,expectedAlpha}));
          const px=(x+.5)*48/size,py=(y+.5)*48/size;
          const distance=Math.min(...points.map((a,i)=>{const b=points[(i+1)%points.length],dx=b[0]-a[0],dy=b[1]-a[1];
            return (dx*(py-a[1])-dy*(px-a[0]))/Math.hypot(dx,dy);}));
          if(distance<1.5*48/size)continue;
          minimum=Math.min(minimum,alpha);samples++;
          if(alpha<254)throw Error('Transparent logo seam at '+JSON.stringify({size,x,y,alpha}));
        }
        if(samples<100)throw Error('Logo seam check did not cover its interior');
        results.push({size,samples,minimumAlpha:minimum,maximumEdgeDeviation:edgeDeviation});
      }
      return results;
    }""")


def readable_surface(page, selector):
    result = page.locator(selector).evaluate("""el => {
      const style=getComputedStyle(el), r=el.getBoundingClientRect();
      const luminance=color=>{const linear=color.match(/[\\d.]+/g).slice(0,3).map(Number).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
        return .2126*linear[0]+.7152*linear[1]+.0722*linear[2];};
      const a=luminance(style.color),b=luminance(style.backgroundColor);
      return {text:style.color,background:style.backgroundColor,contrast:(Math.max(a,b)+.05)/(Math.min(a,b)+.05),
        left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};
    }""")
    assert result["contrast"] >= 4.5, (selector, result)
    return result


def edit_color_hex(page, key, value):
    """Edit the actual field inside its popover and close with keyboard focus restored."""
    button = page.locator(f"#{key}Picker")
    panel = page.locator(f"#{key}Popover")
    if panel.is_hidden():
        button.click()
    panel.wait_for(state="visible")
    page.locator(f"#{key}Hex").fill(value)
    page.keyboard.press("Escape")
    assert panel.is_hidden() and button.evaluate("el=>document.activeElement===el")


def wait_for_saved_palette(page):
    """Wait for the persisted acknowledgement, not the optimistic local preview."""
    wait_for_ui(page, "document.querySelector('[data-appearance-save-status]')?.dataset.saveState === 'saved'", timeout=5000)


def save_palette(page, theme, accent, *, surface=None, text=None):
    chosen = page.evaluate("([themeColor, accentColor]) => AppearanceColors.resolve({themeColor, accentColor})", [theme, accent])
    if surface is not None:
        chosen["surfaceColor"] = surface
    if text is not None:
        chosen["textColor"] = text
    for key, value in chosen.items():
        edit_color_hex(page, key, value)
    wait_for_saved_palette(page)
    wait_for_ui(page, "colors => Object.entries(colors).every(([key, value]) => state.experience.preferences[key] === value.toLowerCase())",
                           arg=chosen)
    settle(page)


def check_initial_swatches(page):
    """Read all four saved colors before clicking a picker or editing its HEX."""
    observations = {}
    for key in ("themeColor", "surfaceColor", "accentColor", "textColor"):
        value = page.locator(f"#{key}Hex").input_value().lower()
        assert len(value) == 7 and value.startswith("#"), value
        rgb = "rgb(" + ", ".join(str(int(value[start:start + 2], 16)) for start in (1, 3, 5)) + ")"
        wait_for_ui(page, """([key, expected]) => {
          const fill=document.querySelector('#'+key+'Picker .appearance-swatch-fill');
          return fill && getComputedStyle(fill).backgroundColor === expected;
        }""", arg=[key, rgb], timeout=3000)
        button = page.locator(f"#{key}Picker")
        assert button.get_attribute("data-color-value") == value
        assert button.get_attribute("aria-expanded") == "false"
        observations[key] = {"hex": value, "rendered": rgb, "opened": False}
    return observations


def check_style_policy(page):
    """Prove this browser rejects the old initial-style path, but permits CSSOM."""
    result = page.evaluate("""() => {
      const probe=document.createElement('div');
      probe.hidden=true;
      document.body.append(probe);
      try {
        probe.setAttribute('style','background-color: rgb(1, 2, 3)');
        const inlineBlocked=getComputedStyle(probe).backgroundColor!=='rgb(1, 2, 3)';
        probe.style.backgroundColor='rgb(7, 8, 9)';
        return {inlineBlocked,cssomAllowed:getComputedStyle(probe).backgroundColor==='rgb(7, 8, 9)'};
      } finally { probe.remove(); }
    }""")
    assert result == {"inlineBlocked": True, "cssomAllowed": True}, result
    return result


def check_memory_stepper(page, output, label):
    field = page.locator("#ram")
    up, down = page.locator('[data-memory-step="1"]'), page.locator('[data-memory-step="-1"]')
    assert field.get_attribute("type") == "number"
    assert [field.get_attribute(key) for key in ("min", "max", "step")] == ["1024", "32768", "256"]
    assert page.locator('label[for="ram"]').inner_text() == "Оперативная память для игры, МБ"
    field.fill("4096")
    hover = []
    for button in (up, down):
        assert button.get_attribute("aria-label") and button.get_attribute("aria-controls") == "ram"
        button.hover()
        settle(page)
        background = button.evaluate("el=>getComputedStyle(el).backgroundColor")
        assert background == "rgba(0, 0, 0, 0)", background
        hover.append(background)
    up.click()
    assert field.input_value() == "4352"
    down.click()
    assert field.input_value() == "4096"
    field.focus()
    page.keyboard.press("ArrowUp")
    assert field.input_value() == "4352"
    page.keyboard.press("ArrowDown")
    assert field.input_value() == "4096"
    field.fill("32768")
    assert up.is_disabled() and down.is_enabled()
    field.fill("1024")
    assert down.is_disabled() and up.is_enabled()
    field.fill("")
    assert field.input_value() == "" and up.is_enabled() and down.is_enabled()
    up.click()
    assert field.input_value() == "1024"
    field.fill("")
    up.hover()
    settle(page)
    page.locator(".memory-setting").screenshot(path=str(output / (label + "-memory-hover.png")))
    return {"hoverBackgrounds": hover, "step": 256, "keyboard": True, "bounds": [1024, 32768], "automaticValue": field.input_value()}


def check_color_picker(page, key, restored_color, output, label):
    """Use the rendered square and native range keyboard input, never injected color events."""
    field = page.locator(f"#{key}Hex")
    button = page.locator(f"#{key}Picker")
    panel = page.locator(f"#{key}Popover")
    assert field.is_hidden(), "HEX must be inside the closed color picker"
    button.scroll_into_view_if_needed()
    button.click()
    panel.wait_for(state="visible")
    assert page.evaluate("document.activeElement.dataset.colorAxis") == "s"
    assert button.get_attribute("aria-expanded") == "true"
    assert page.locator(".appearance-popover:visible").count() == 1
    field.fill("#305070")
    dimensions = field.evaluate("""el => {
      const panel=el.closest('[data-color-popover]'),hue=panel.querySelector('[data-color-axis="h"]');
      const a=el.getBoundingClientRect(),b=hue.getBoundingClientRect();
      return {inside:panel.dataset.colorPopover===el.dataset.colorHex,
        hex:{width:a.width,height:a.height,top:a.top,bottom:a.bottom,left:a.left,right:a.right},
        hue:{width:b.width,top:b.top,bottom:b.bottom,left:b.left,right:b.right}};
    }""")
    assert dimensions["inside"] and dimensions["hex"]["top"] > dimensions["hue"]["bottom"], dimensions
    assert abs(dimensions["hex"]["width"] - dimensions["hue"]["width"]) <= 1, dimensions
    panel.locator('[data-color-axis="s"]').focus()

    def popup_bounds():
        bounds = panel.evaluate("""el => {
          const r=el.getBoundingClientRect();
          return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height,
            viewportWidth:document.documentElement.clientWidth,viewportHeight:innerHeight};
        }""")
        assert bounds["left"] >= 0 and bounds["top"] >= 0, bounds
        assert bounds["right"] <= bounds["viewportWidth"] + 1 and bounds["bottom"] <= bounds["viewportHeight"] + 1, bounds
        return bounds

    first_bounds = popup_bounds()
    saturation = panel.locator('[data-color-axis="s"]')
    brightness = panel.locator('[data-color-axis="v"]')
    hue = panel.locator('[data-color-axis="h"]')
    assert page.evaluate("document.activeElement.dataset.colorAxis") == "s"
    previous_saturation = int(saturation.input_value())
    page.keyboard.press("ArrowRight")
    assert int(saturation.input_value()) == previous_saturation + 1
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.dataset.colorAxis") == "v"
    previous_brightness = int(brightness.input_value())
    page.keyboard.press("ArrowDown")
    assert int(brightness.input_value()) == previous_brightness - 1
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.dataset.colorAxis") == "h"
    before_hue = field.input_value()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    assert hue.input_value() == "1" and field.input_value() != before_hue
    square = panel.locator(f'[data-color-square="{key}"]').bounding_box()
    assert square and square["width"] > 0 and square["height"] > 0, square
    page.mouse.move(square["x"] + square["width"] * .4, square["y"] + square["height"] * .6)
    page.mouse.down()
    page.mouse.move(square["x"] + square["width"] * .72, square["y"] + square["height"] * .22, steps=4)
    page.mouse.up()
    assert abs(int(saturation.input_value()) - 72) <= 2
    assert abs(int(brightness.input_value()) - 78) <= 2
    selected = field.input_value()
    assert len(selected) == 7 and selected.startswith("#")
    assert button.get_attribute("data-color-value") == selected.lower()
    if key != "textColor":
        assert page.evaluate("([key,value]) => document.documentElement.style.getPropertyValue(({themeColor:'--bg',surfaceColor:'--card',accentColor:'--accent-fill'})[key]) === value", [key, selected.lower()])
    channels = [int(selected[start:start + 2], 16) for start in (1, 3, 5)]
    expected_swatch = "rgb(" + ", ".join(str(channel) for channel in channels) + ")"
    # Input state updates synchronously. The universal reduced-motion rule
    # still gives descendants a .01ms transition, completed on the next frame.
    # Wait for the exact selected color; never accept the preceding drag point.
    wait_for_ui(page, """([key, color]) => {
      const fill=document.querySelector('#'+key+'Picker .appearance-swatch-fill');
      return fill && getComputedStyle(fill).backgroundColor===color;
    }""", arg=[key, expected_swatch], timeout=3000)
    swatch = button.locator(".appearance-swatch-fill").evaluate("el=>getComputedStyle(el).backgroundColor")
    assert swatch == expected_swatch, (swatch, selected)
    rendered = colors_and_contrast(page)
    assert all(ratio >= 4.5 for ratio in rendered["contrast"].values()), rendered
    page.keyboard.press("Escape")
    assert panel.is_hidden() and button.get_attribute("aria-expanded") == "false"
    assert button.evaluate("el=>document.activeElement===el"), "Escape did not return focus to the color field"

    # HEX stays in the popup and reopening retains both typed and dragged state.
    edit_color_hex(page, key, restored_color)
    button.click()
    panel.wait_for(state="visible")
    assert field.input_value() == restored_color.upper()
    reopened_bounds = popup_bounds()
    readable_surface(page, f"#{key}Popover")
    geometry(page)
    page.screenshot(path=str(output / (label + "-" + key + "-picker.png")))
    page.mouse.click(5, 5)
    assert panel.is_hidden() and button.get_attribute("aria-expanded") == "false", "Clicking outside left the color picker open"
    return {"hexBelowHue": dimensions, "opened": first_bounds, "reopened": reopened_bounds,
            "pointerSelected": selected, "keyboardChannels": ["s", "v", "h"], "escapeReturnedFocus": True, "outsideClosed": True}


def check_palettes(page, api, output, label, exhaustive):
    navigate(page, "settings", ".appearance-color")
    assert page.locator('.appearance-theme, .appearance-accent, [name="uiTheme"], [name="uiAccent"]').count() == 0
    assert page.locator('.appearance-settings input[type="color"]').count() == 0
    assert page.locator('.appearance-settings button[data-color-picker]').count() == 4
    assert page.locator("#reducedMotion").is_checked()
    assert api.preferences["reducedMotion"] is True
    page.locator("#uiScale").select_option("120")
    colors = []
    choices = (("#182b2d", "#efc977"), ("#151b32", "#7bbaf7"), ("#2e2038", "#e0a4db"), ("#edf2f5", "#296cd3"))
    for index, (theme, accent) in enumerate(choices):
        save_palette(page, theme, accent)
        colors.append(colors_and_contrast(page))
        colors[-1]["swatchesAfterSave"] = check_initial_swatches(page)
        assert all(ratio >= 4.5 for ratio in colors[-1]["contrast"].values()), colors[-1]
        check_shell(page, api.native)
        if api.native:
            colors[-1]["titlebar"] = readable_surface(page, "#windowBar")
        assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)") == 18
        assert page.locator("body").evaluate("el => el.classList.contains('reduced-motion')")
        assert api.preferences["reducedMotion"] is True
        colors[-1]["appearanceLayout"] = check_appearance_layout(page)
        geometry(page)
        if index in (1, 3):
            page.locator(".appearance-settings").scroll_into_view_if_needed()
            page.screenshot(path=str(output / (label + "-custom-" + str(index) + "-settings.png")))
        colors[-1]["primaryAction"] = check_primary_palette_action(page)
    for surface in ("body", "panel", "field"):
        assert len({json.dumps(row[surface]) for row in colors}) == 4, (surface, colors)
    if exhaustive:
        for theme, accent in (("#666666", "#ffffff"), ("#ffffff", "#ffffff"), ("#00ff00", "#0033ff")):
            save_palette(page, theme, accent)
            result = colors_and_contrast(page)
            assert all(ratio >= 4.5 for ratio in result["contrast"].values()), result
            result["primaryAction"] = check_primary_palette_action(page)
            colors.append(result)
    save_palette(page, "#101516", "#c5f478")
    colors[0]["pickerChecks"] = [
        check_color_picker(page, "themeColor", "#182b2d", output, label),
        check_color_picker(page, "surfaceColor", "#2c3c45", output, label),
        check_color_picker(page, "accentColor", "#efc977", output, label),
        check_color_picker(page, "textColor", "#e3ecf5", output, label),
    ]
    assert page.locator("#themeColorHex").input_value().lower() == "#182b2d"
    edit_color_hex(page, "accentColor", "#abc")
    wait_for_saved_palette(page)
    settle(page)
    assert api.preferences["accentColor"] == "#aabbcc"
    assert api.preferences["reducedMotion"] is True
    expected = dict(api.preferences)
    saved = sum(row["action"] == "experiencePreferences" for row in api.actions)
    edit_color_hex(page, "themeColor", "#12GGGG")
    settle(page)
    assert page.locator("#themeColorHex").get_attribute("aria-invalid") == "true"
    assert sum(row["action"] == "experiencePreferences" for row in api.actions) == saved
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    navigate(page, "settings", ".appearance-color")
    for key in ("themeColor", "surfaceColor", "accentColor", "textColor"):
        assert page.locator(f"#{key}Hex").input_value().lower() == expected[key]
    colors[0]["swatchesAfterReload"] = check_initial_swatches(page)
    colors[0]["independentColors"] = check_independent_colors(page, api)
    colors[0]["pickerEndpoints"] = check_picker_endpoints(page, exhaustive)
    colors[0]["reset"] = check_appearance_reset(page, api, output, label)
    return colors


def check_picker_endpoints(page, exhaustive):
    results = []
    endpoints = [("black", "Home", "Home", "Home")]
    if exhaustive:
        endpoints += [("white", "Home", "End", "Home"), ("red", "End", "End", "Home")]
    for label, saturation, brightness, hue in endpoints:
        for key in ("themeColor", "surfaceColor", "accentColor", "textColor"):
            page.locator(f"#{key}Picker").click()
            panel = page.locator(f"#{key}Popover")
            for axis, endpoint in (("s", saturation), ("v", brightness), ("h", hue)):
                channel = panel.locator(f'[data-color-axis="{axis}"]')
                channel.focus()
                page.keyboard.press(endpoint)
            readable_surface(page, f"#{key}Popover")
            page.keyboard.press("Escape")
        rendered = colors_and_contrast(page)
        assert all(ratio >= 4.5 for ratio in rendered["contrast"].values()), rendered
        assert page.locator('[data-experience="resetPreferences"]').is_enabled()
        geometry(page)
        results.append({"endpoint": label, "rendered": rendered})
    if exhaustive:
        # Black keeps its HSV hue/saturation while the popup is closed.
        key = "accentColor"
        edit_color_hex(page, key, "#00ff00")
        page.locator(f"#{key}Picker").click()
        panel = page.locator(f"#{key}Popover")
        panel.locator('[data-color-axis="v"]').focus()
        page.keyboard.press("Home")
        page.keyboard.press("Escape")
        page.locator(f"#{key}Picker").click()
        panel.locator('[data-color-axis="v"]').focus()
        page.keyboard.press("End")
        assert page.locator(f"#{key}Hex").input_value() == "#00FF00"
        page.keyboard.press("Escape")
        for background, panels, text in (("#ffffff", "#000000", "#ffffff"), ("#777777", "#000000", "#000000"), ("#000000", "#ffffff", "#ffffff")):
            edit_color_hex(page, "themeColor", background)
            edit_color_hex(page, "surfaceColor", panels)
            edit_color_hex(page, "textColor", text)
            rendered = colors_and_contrast(page)
            assert all(ratio >= 4.5 for ratio in rendered["contrast"].values()), rendered
            results.append({"opposingBackgrounds": [background, panels], "rendered": rendered})
    return results


def check_independent_colors(page, api):
    chosen = {"themeColor": "#172333", "surfaceColor": "#2b4050", "accentColor": "#c6d891", "textColor": "#e4edf5"}
    save_palette(page, chosen["themeColor"], chosen["accentColor"], surface=chosen["surfaceColor"], text=chosen["textColor"])
    before = page.evaluate("() => Object.fromEntries(['--bg','--side','--card','--card2','--text','--accent-fill'].map(key => [key, document.documentElement.style.getPropertyValue(key)]))")
    edit_color_hex(page, "themeColor", "#203346")
    after = page.evaluate("() => Object.fromEntries(['--bg','--side','--card','--card2','--text','--accent-fill'].map(key => [key, document.documentElement.style.getPropertyValue(key)]))")
    assert before["--bg"] != after["--bg"]
    assert all(before[key] == after[key] for key in ("--side", "--card", "--card2", "--text", "--accent-fill")), (before, after)
    edit_color_hex(page, "textColor", "#bfd5ed")
    assert page.evaluate("document.documentElement.style.getPropertyValue('--text')") == "#bfd5ed"
    page.locator("#reducedMotion").uncheck()
    assert not page.locator("body").evaluate("el => el.classList.contains('reduced-motion')")
    wait_for_saved_palette(page)
    wait_for_ui(page, "state.experience.preferences.reducedMotion === false && state.experience.preferences.textColor === '#bfd5ed'")
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "settings", ".appearance-color")
    assert not page.locator("#reducedMotion").is_checked()
    assert api.preferences["textColor"] == "#bfd5ed"
    return {"before": before, "mainOnly": after, "manualText": "#bfd5ed", "reducedMotionPersisted": False}


def check_appearance_reset(page, api, output, label):
    assert page.locator('[data-experience="savePreferences"]').count() == 0
    reset = page.locator('[data-experience="resetPreferences"]')
    reset.scroll_into_view_if_needed()
    buttons = page.locator(".appearance-actions").evaluate("""el => [...el.querySelectorAll('button:not([hidden])')].map(button => {
      const r=button.getBoundingClientRect();return {action:button.dataset.experience,left:r.left,right:r.right,top:r.top,bottom:r.bottom};
    })""")
    assert [item["action"] for item in buttons] == ["resetPreferences"]
    page.locator("#uiScale").select_option("120")
    page.locator("#reducedMotion").check()
    wait_for_saved_palette(page)
    settle(page)
    previous_unrelated = api.preferences.get("checkUpdatesOnStart")
    # Defaults must remain usable even if an unsaved HEX is invalid.
    edit_color_hex(page, "themeColor", "#broken")
    reset.click()
    wait_for_saved_palette(page)
    wait_for_ui(page, "state.experience.preferences.scale === 100 && state.experience.preferences.reducedMotion === false")
    settle(page)
    expected = {"themeColor": "#101516", "surfaceColor": "#192021", "accentColor": "#c5f478", "textColor": "#f1f3ec"}
    assert all(api.preferences[key] == value for key, value in expected.items())
    assert api.preferences.get("checkUpdatesOnStart") == previous_unrelated
    assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)") == 15
    assert not page.locator("#reducedMotion").is_checked()
    assert not page.locator("body").evaluate("el => el.classList.contains('reduced-motion')")
    assert all(page.locator(f"#{key}Hex").input_value().lower() == value for key, value in expected.items())
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "settings", ".appearance-color")
    swatches = check_initial_swatches(page)
    assert all(swatches[key]["hex"] == value for key, value in expected.items())
    assert page.locator("#uiScale").input_value() == "100"
    assert not page.locator("#reducedMotion").is_checked()
    page.locator(".appearance-actions").scroll_into_view_if_needed()
    layout = check_appearance_layout(page)
    geometry(page)
    page.screenshot(path=str(output / (label + "-appearance-defaults.png")))
    return {"buttons": buttons, "layout": layout, "swatchesAfterReload": swatches, "scale": 100, "reducedMotion": False, "persisted": True}


def check_home_color_correction(page, api, output, label):
    """Keep original Home artwork and a red bell while saved text and icons change."""
    navigate(page, "home", ".hero")
    assert page.locator(".page-head h1").inner_text() == "Игровая панель"
    assert page.locator(".page-head h1 svg, .build-picker > span").count() == 0
    assert page.locator("#homeBuild").get_attribute("aria-label") == "Активная сборка"

    def snapshot():
        return page.evaluate("""() => {
          const color = selector => getComputedStyle(document.querySelector(selector)).color;
          const face = name => getComputedStyle(document.querySelector('aside .brand-face-'+name)).fill;
          const canvas=document.querySelector('#harborScene'),box=canvas.getBoundingClientRect();
          return {text:Object.fromEntries(['.hero .eyebrow','.hero h2','.hero .tag','.hero .secondary'].map(s=>[s,color(s)])),
            faces:['left','right','top'].map(face),filter:getComputedStyle(canvas).filter,
            scene:canvas.toDataURL(),overlay:getComputedStyle(document.querySelector('.hero'),'::before').backgroundImage,
            bell:getComputedStyle(document.querySelector('.notification-dot')).backgroundColor,
            tiles:[...document.querySelectorAll('.tile-icon')].map(el=>getComputedStyle(el).color),
            pixels:{width:canvas.width,height:canvas.height,cssWidth:box.width,cssHeight:box.height,dpr:devicePixelRatio}};
        }""")

    before = snapshot()
    logo_seams = check_logo_seams(page)
    assert before["faces"] == ["rgb(62, 184, 102)", "rgb(33, 130, 74)", "rgb(134, 235, 141)"], before
    pixels = before["pixels"]
    assert pixels["width"] >= pixels["cssWidth"] * min(3, pixels["dpr"]), pixels
    assert pixels["height"] >= pixels["cssHeight"] * min(3, pixels["dpr"]), pixels
    page.screenshot(path=str(output / (label + "-home-default.png")))
    navigate(page, "settings", ".appearance-color")
    edit_color_hex(page, "accentColor", "#8cbcff")
    edit_color_hex(page, "textColor", "#f0d4e9")
    wait_for_saved_palette(page)
    assert api.preferences["accentColor"] == "#8cbcff" and api.preferences["textColor"] == "#f0d4e9"
    navigate(page, "home", ".hero")
    after = snapshot()
    assert all(value == "rgb(240, 212, 233)" for value in after["text"].values()), after
    assert before["filter"] == after["filter"] == "none", "The original panorama was color-filtered"
    assert before["scene"] == after["scene"], "Changing colors altered the original scene pixels"
    assert before["overlay"] == after["overlay"], "Changing colors repainted the original panorama gradient"
    assert before["faces"] != after["faces"], "The independent logo hue stopped following the accent"
    assert before["bell"] == after["bell"], "The notification badge must stay red"
    assert all(a != b for a, b in zip(before["tiles"], after["tiles"])), (before, after)
    geometry(page)
    page.screenshot(path=str(output / (label + "-home-custom.png")))
    # Keep only compact evidence; the in-memory data URLs were compared above.
    before.pop("scene")
    after.pop("scene")
    navigate(page, "settings", ".appearance-color")
    page.locator('[data-experience="resetPreferences"]').click()
    wait_for_saved_palette(page)
    return {"default": before, "custom": after, "logoSeams": logo_seams, "persisted": True, "gamepadRemoved": True, "pickerLabelHidden": True}


def check_gallery(page, api, output, label):
    navigate(page, "gallery", ".gallery-download")
    count = len(api.images)
    assert page.locator(".gallery-card").count() == page.locator(".gallery-card .gallery-download").count() == count
    assert page.locator(".gallery-card .gallery-delete").count() == count
    before = copy.deepcopy(api.images)
    page.locator(".gallery-photo").first.click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open"), "Clicking a photo opened the retired viewer"
    assert page.locator('[data-experience="image"], .gallery-open').count() == 0
    page.locator(".gallery-card input[type=checkbox]").first.check()
    assert page.locator(".gallery-card").first.get_attribute("class").endswith("selected")
    page.locator(".gallery-card .gallery-download").first.click()
    settle(page)
    assert api.images == before, "Native export changed source screenshots"
    exports = [row for row in api.actions if row["action"] == "experienceDownloadScreenshot"]
    assert len(exports) == 1 and exports[0]["name"] == before[0]["name"] and exports[0]["token"] == before[0]["token"]
    metrics = page.locator(".gallery-card").first.evaluate("""el => [...el.querySelectorAll('.gallery-icon')].map(button => {
      const r = button.getBoundingClientRect(); return {left:r.left, right:r.right, width:r.width, top:r.top,
        reachable: document.elementFromPoint(r.left+r.width/2, r.top+r.height/2)?.closest('button') === button};});""")
    assert all(row["reachable"] and row["width"] <= 40 for row in metrics), metrics
    assert metrics[0]["right"] <= metrics[1]["left"] + 1, metrics
    geometry(page)
    page.screenshot(path=str(output / (label + "-gallery-actions.png")))
    page.locator(".gallery-card .gallery-delete").first.click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    assert page.locator(".gallery-card").count() == count - 1
    api.empty = True
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    page.locator(".welcome-panel").wait_for()
    assert page.locator(".welcome-panel").inner_text().startswith("Привет!")
    assert page.locator(".welcome-mark, .welcome-eyebrow, .welcome-panel svg").count() == 0
    assert page.locator("#view button, #view select, #view a").count() == 0
    welcome = full_width_surface(page, ".welcome-panel")
    assert page.locator(".welcome-panel > p").evaluate_all("""els => els.every(el => {
      const parent=el.parentElement,style=getComputedStyle(parent),r=el.getBoundingClientRect();
      const width=parent.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
      return Math.abs(r.width-width)<1 && getComputedStyle(el).maxWidth==='none';
    })"""), "The welcome copy is constrained to a narrow text column"
    assert page.locator(".welcome-signoff").evaluate("""el => {
      const reference=getComputedStyle(el.previousElementSibling), style=getComputedStyle(el);
      return style.color===reference.color && style.fontSize===reference.fontSize && style.fontWeight===reference.fontWeight;
    }"""), "Welcome sign-off differs from the surrounding text"
    geometry(page)
    page.screenshot(path=str(output / (label + "-empty-home.png")))
    navigate(page, "gallery", "#view .empty")
    assert page.locator("#view .empty").inner_text() == "У вас пока нет скриншотов"
    assert page.locator("#view button, #view select, #view a").count() == 0
    api.empty = False
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    return {"nativeExports": len(exports), "cardIcons": metrics, "emptyGallery": True, "welcomeHome": True, "welcomeBounds": welcome}


def zoom_prevention(page, native):
    prevention = page.evaluate("""() => {
      const keyboard = ['+', '-', '0', '='].map(key => {const e = new KeyboardEvent('keydown', {key, ctrlKey:true, bubbles:true, cancelable:true}); document.dispatchEvent(e); return e.defaultPrevented;});
      const zoom = new WheelEvent('wheel', {ctrlKey:true, deltaY:-100, bubbles:true, cancelable:true}); document.dispatchEvent(zoom);
      const scroll = new WheelEvent('wheel', {deltaY:100, bubbles:true, cancelable:true}); document.dispatchEvent(scroll);
      return {keyboard, zoom:zoom.defaultPrevented, scroll:scroll.defaultPrevented};
    }""")
    assert all(blocked == native for blocked in prevention["keyboard"]), prevention
    assert prevention["zoom"] == native and not prevention["scroll"], prevention
    return prevention


def check_shell_controls(page, api):
    check_shell(page, api.native)
    prevention = zoom_prevention(page, api.native)
    if not api.native:
        assert not any(row["action"] == "windowControl" for row in api.actions), "Classic shell sent a custom-frame command"
        before = sum(row["action"] == "openDownloads" for row in api.actions)
        page.locator('.header-downloads[data-act="openDownloads"]').click()
        settle(page)
        assert sum(row["action"] == "openDownloads" for row in api.actions) == before + 1
        return {**prevention, "classicShell": True, "headerDownloads": True}
    caption = readable_surface(page, "#windowBar")
    caption["logo"] = check_accent_logo(page, "#windowBar .brand-mark", "#windowBar")
    assert abs(caption["top"]) <= 1 and abs(caption["left"]) <= 1
    assert caption["height"] == 36 and abs(caption["width"] - page.viewport_size["width"]) <= 1, caption
    for command in ("downloads", "minimize", "maximize", "maximize"):
        page.locator('#windowBar [data-native-window="' + command + '"]').click()
        settle(page)
        last = [row for row in api.actions if row["action"] == "windowControl"][-1]
        assert last["command"] == command and last["marker"] == MARKER, last
        if command == "maximize":
            assert page.locator('#windowBar [data-native-window="maximize"]').get_attribute("aria-label") == ("Восстановить окно" if api.window_maximized else "Развернуть")
    assert not api.window_maximized, "Maximize did not toggle back to normal state"
    page.locator('#windowBar [data-native-window="close"]').click()
    settle(page)
    assert [row for row in api.actions if row["action"] == "windowControl"][-1]["command"] == "close"
    # A genuine browser fallback keeps Downloads available, without claiming
    # that it can minimize or close a native application frame.
    native_registrations = sum(row["action"] == "fitWindow" for row in api.actions)
    page.evaluate("sessionStorage.removeItem('blockharbor-window')")
    page.goto(ORIGIN + "/#" + TOKEN)
    # Startup removes its query/hash with replaceState. Navigating to this hash
    # alone therefore reuses the attached document; reload to open browser mode.
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    check_shell(page, False)
    zoom_prevention(page, False)
    assert sum(row["action"] == "fitWindow" for row in api.actions) == native_registrations, "Browser fallback registered a native window"
    page.locator('[data-act="openDownloads"]').click()
    settle(page)
    assert any(row["action"] == "openDownloads" for row in api.actions)
    return {**prevention, "geometry": caption, "browserFallbackDownloads": True}


def check_profile_sizing(page):
    if page.locator("#skinPreview").count():
        wait_for_ui(page, "document.querySelector('#skinPreview')?.complete && document.querySelector('#skinPreview')?.naturalWidth > 0")
    layout = page.locator(".profile-panels .side-panel").evaluate("""panel => {
      const stage=panel.querySelector('.skin-stage'), stack=panel.querySelector(':scope > .stack');
      const box=el=>{const r=el.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,height:r.height};};
      const visible=[...stack.children].filter(el=>el.getBoundingClientRect().height>0);
      const image=stage.querySelector('img');
      return {viewportWidth:innerWidth,desktop:innerWidth>1100,minimumHeight:parseFloat(getComputedStyle(stage).minHeight),
        stage:box(stage),stack:box(stack),lastControl:box(visible.at(-1)),
        image:image?{...box(image),fit:getComputedStyle(image).objectFit}:null};
    }""")
    if layout["desktop"]:
        # A stretched stack can conceal the old blank Save row. Compare with
        # the final visible control, not with the stack's stretched height.
        assert abs(layout["stage"]["bottom"] - layout["lastControl"]["bottom"]) <= 1, layout
        assert abs(layout["stage"]["top"] - layout["stack"]["top"]) <= 1, layout
        if image := layout["image"]:
            assert image["fit"] == "contain", layout
            for edge in ("left", "top"):
                assert image[edge] >= layout["stage"][edge] + 19, layout
            for edge in ("right", "bottom"):
                assert image[edge] <= layout["stage"][edge] - 19, layout
    else:
        expected_minimum = 160 if layout["viewportWidth"] <= 720 else 180
        assert layout["minimumHeight"] == expected_minimum, layout
        assert layout["stage"]["height"] >= expected_minimum, layout
    return layout


def check_build_controls_and_profile(page, api, output, label):
    navigate(page, "builds", ".build-row:not(.archived-build)")
    selected_row = f'.build-row[data-profile="{api.profile["id"]}"]'
    controls = page.locator(selected_row).evaluate("""row => {
      const selectors=['[data-build-settings]','[data-export-build]','[data-remove-build]'];
      return selectors.map(selector=>{const el=row.querySelector(selector),r=el.getBoundingClientRect();
        return {selector,height:r.height,top:r.top,bottom:r.bottom,visible:r.width>0 && r.height>0};});
    }""")
    assert all(control["visible"] for control in controls), controls
    assert max(c["height"] for c in controls)-min(c["height"] for c in controls) < 1, controls
    assert max(c["top"] for c in controls)-min(c["top"] for c in controls) < 1, controls
    readable_surface(page, selected_row + " [data-remove-build]")
    geometry(page)
    page.screenshot(path=str(output / (label + "-build-controls.png")))

    api.skin_sharing = {"state": "conflict", "message": "Для этого ника сохранён другой ключ общего скина. Играть с этим ником и своим локальным скином можно.",
                       "canPlay": True, "recoverySaved": False}
    navigate(page, "profile", "#nick")
    assert page.locator("#skinSharingStatus").count() == 0, "A shared-skin ownership conflict still shows the removed warning"
    assert page.locator("#nick").input_value() == "Player"
    assert page.locator('[data-act="saveProfile"]').count() == 0
    assert page.locator('.profile-heading [data-act="pickSkin"]').is_enabled()
    empty_profile_size = check_profile_sizing(page)
    assert "В гардеробе пока пусто. Сначала выбери скин в профиле." in page.locator("#wardrobe").inner_text()
    page.locator("#nick").fill("NewWalker")
    page.locator("#nick").fill("Player")
    page.evaluate("ProfileUI.flushProfile()")
    assert page.locator("#skinSharingStatus").count() == 0
    page.screenshot(path=str(output / (label + "-profile-local-skin.png")))

    api.skin_sharing = {"state": "unavailable", "message": "Не удалось передать скин друзьям. Игра запустится с локальным скином; передача повторится при следующем запуске.",
                       "canPlay": True, "recoverySaved": True}
    page.evaluate("refresh()")
    settle(page)
    status = page.locator("#skinSharingStatus")
    status.wait_for(state="visible")
    assert status.inner_text() == api.skin_sharing["message"], "A real skin-service outage lost its profile status"
    assert page.locator("#nick").input_value() == "Player"
    assert page.locator('[data-act="saveProfile"]').count() == 0
    assert page.locator('.profile-heading [data-act="pickSkin"]').is_enabled()
    page.locator("#nick").fill("NewWalker")
    assert status.is_hidden(), "A previous nickname's sharing status leaked into an edited nickname"
    page.locator("#nick").fill("Player")
    assert status.is_visible()
    page.evaluate("ProfileUI.flushProfile()")
    page.screenshot(path=str(output / (label + "-profile-skin-unavailable.png")))
    api.skin_sharing = {"state": "local", "message": "", "canPlay": True, "recoverySaved": True}
    page.evaluate("refresh()")
    settle(page)
    assert page.locator("#skinSharingStatus").count() == 0
    # Exercise the production input/picker flow against the partial API contract.
    # Successful saves remain silent and never replace the current job snapshot.
    previous_job = copy.deepcopy(api.job)
    page.locator("#nick").fill("AutoSavedPlayer")
    wait_for_ui(page, "state.nickname === 'AutoSavedPlayer' && !characterDraft().dirty.nickname")
    assert api.player_values["nickname"] == "AutoSavedPlayer"
    assert page.locator("#profileSaveStatus").is_hidden()
    assert page.locator("#profileSaveRetry").is_hidden()
    png = io.BytesIO()
    Image.new("RGBA", (64, 64), (70, 120, 200, 255)).save(png, "PNG")
    page.locator("#skinPick").set_input_files({"name": "autosave-skin.png", "mimeType": "image/png", "buffer": png.getvalue()})
    wait_for_ui(page, "state.skin === true && !characterDraft().file")
    page.locator("#skinModel").select_option("slim")
    wait_for_ui(page, "state.model === 'slim' && !characterDraft().dirty.model")
    assert api.player_values["skin"] and api.player_values["model"] == "slim"
    assert api.job == previous_job, "Character autosave replaced an unrelated operation"
    assert not page.locator('[data-act="saveProfile"], #useFabricSkin').count()
    heading = page.locator(".profile-heading").evaluate("""el => {
      const h = el.querySelector('h3').getBoundingClientRect(), b = el.querySelector('button').getBoundingClientRect();
      return {titleRight:h.right, titleBottom:h.bottom, buttonLeft:b.left, buttonTop:b.top};
    }""")
    assert heading["buttonLeft"] >= heading["titleRight"] - 1 or heading["buttonTop"] >= heading["titleBottom"] - 1, heading
    page.evaluate("refresh()")
    settle(page)
    assert page.locator("#nick").input_value() == "AutoSavedPlayer"
    assert page.locator("#skinModel").input_value() == "slim"
    assert page.locator("#profileSaveStatus").is_hidden()
    saved_profile_size = check_profile_sizing(page)
    geometry(page)
    page.screenshot(path=str(output / (label + "-profile-autosaved.png")))
    return {"controls": controls, "sharingConflictAllowsLocalProfile": True,
            "sharingConflictHidden": True, "unavailableSharingStatusVisible": True,
            "characterAutosave": True, "pickerInHeading": heading,
            "emptyProfileSizing": empty_profile_size, "savedProfileSizing": saved_profile_size}


def check_download_dock(page, api, output, label):
    previous_colors = dict(api.preferences)
    api.job.update(id="desktop-download", action="packInstall", busy=True, ok=True,
                   message="Скачиваем модпак…", contentTransfers={"tasks": [{
                       "id": "desktop-file", "category": "modpack", "state": "downloading",
                       "title": "example.jar", "bytes": 37, "total": 100, "rate": 5,
                   }]})
    panel = page.locator("#downloadProgress")
    observations = []
    for theme in ("#101516", "#edf1f4"):
        # This sweep checks a coherent dark/light palette. Explicit text and
        # panel colors are independent now, so do not carry white text from a
        # previous dark selection into the forced light-background fixture.
        api.preferences.update(page.evaluate(
            "([themeColor, accentColor]) => AppearanceColors.resolve({themeColor, accentColor})",
            [theme, previous_colors["accentColor"]],
        ))
        # A new document intentionally adopts this externally supplied fixture palette.
        page.reload()
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        settle(page)
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()") == theme
        page.evaluate("tick(true)")
        panel.wait_for(state="visible")
        assert panel.locator("progress").evaluate("el => el.value === 37 && el.max === 100")
        assert panel.locator("[data-download-percent]").inner_text() == "37%"
        page.evaluate("modal('Проверка загрузки', '<p>Панель остаётся доступной поверх окна.</p>')")
        settle(page)
        bounds = panel.evaluate("""el => {const r=el.getBoundingClientRect(),m=document.querySelector('main').getBoundingClientRect();
          return {left:r.left,edge:r.right,center:(r.left+r.right)/2,width:r.width,top:r.top,bottom:innerHeight-r.bottom,height:r.height,
          mainCenter:(m.left+m.right)/2,mainLeft:m.left,mainRight:m.right,mainWidth:m.width,popover:el.matches(':popover-open')};}""")
        assert abs(bounds["center"] - bounds["mainCenter"]) <= 2 and 0 <= bounds["bottom"] <= 40, bounds
        assert bounds["left"] >= bounds["mainLeft"] + 15 and bounds["edge"] <= bounds["mainRight"] - 15, bounds
        assert bounds["width"] <= min(480, bounds["mainWidth"] - 31) and bounds["top"] >= (36 if api.native else 0) and bounds["popover"], bounds
        assert bounds["height"] <= 84, bounds
        assert panel.evaluate("el => getComputedStyle(el).borderTopWidth") == "0px"
        assert panel.locator("[data-download-cancel]").evaluate("""el => {const r=el.getBoundingClientRect();
          return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button') === el;}""")
        if api.native:
            assert page.locator("#windowBar").evaluate("el => el.parentElement.id === 'dialog' && el.matches(':popover-open')")
            assert page.locator('#windowBar [data-native-window="close"]').evaluate("""el => {const r=el.getBoundingClientRect();
              return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button') === el;}""")
        else:
            assert page.locator("#windowBar").is_hidden()
        observation = {"theme": theme, "bounds": bounds, "surface": readable_surface(page, "#downloadProgress")}
        if api.native:
            observation["titlebar"] = readable_surface(page, "#windowBar")
        observations.append(observation)
        page.screenshot(path=str(output / (label + "-" + theme + "-download-dock.png")))
        page.locator("#dialogClose").click()
        settle(page)
    api.preferences = previous_colors
    api.job.update(busy=False, message="Готово.", contentTransfers={"tasks": []})
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    page.evaluate("tick(true)")
    panel.wait_for(state="hidden")
    settle(page)
    return observations


def check_notification_arrival(page, api, output, label, animated):
    # The preceding download deliberately emits a new completion event. Start
    # a fresh document so this assertion tests history, not that live arrival.
    historical_ids = [item["id"] for item in api.notifications]
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    navigate(page, "home", ".hero")
    page.emulate_media(reduced_motion="no-preference" if animated else "reduce")
    page.evaluate("state.experience.preferences.reducedMotion=false; ExperienceUI.preferences()")
    assert [item["id"] for item in api.notifications] == historical_ids, "Reload created duplicate history events"
    assert page.locator("#notificationArrival").is_hidden(), "History replayed after refresh"
    identifier = max((item["id"] for item in api.notifications), default=0) + 1
    api.notifications.append({"id": identifier, "created": 1770000200, "message": "Сборка готова к путешествию!", "level": "success", "read": False})
    page.evaluate("tick(true)")
    pill = page.locator("#notificationArrival")
    pill.wait_for(state="visible")
    # Finish only the arrival animation so geometry is measured at its resting place.
    pill.evaluate("el => el.getAnimations().filter(a => a.constructor.name === 'CSSAnimation').forEach(a => a.finish())")
    a, b = pill.bounding_box(), page.locator(".notification-bell").bounding_box()
    assert a["x"] >= 12 and a["x"] + a["width"] <= b["x"] - 4, (a, b)
    assert abs(a["y"] + a["height"] / 2 - b["y"] - b["height"] / 2) <= 2, (a, b)
    assert page.locator(".notification-dot").is_visible()
    readable_surface(page, "#notificationArrival")
    page.screenshot(path=str(output / (label + "-notification-arrival.png")))
    if animated:
        wait_for_ui(page, "document.querySelector('#notificationArrival').classList.contains('is-leaving')", timeout=6000)
        transition = pill.evaluate("el => getComputedStyle(el).transitionProperty")
        assert "transform" in transition, transition
        pill.wait_for(state="hidden")
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    assert [item["id"] for item in api.notifications] == historical_ids + [identifier], "Reload duplicated the observed arrival"
    assert pill.is_hidden(), "Reload replayed a previously observed event"
    assert page.locator(".notification-dot").is_visible(), "Reload lost unread history"
    page.locator(".notification-bell").click()
    settle(page)
    assert "Сборка готова к путешествию!" in page.locator(".notification-history").inner_text()
    page.locator("#dialogClose").click()
    page.emulate_media(reduced_motion="reduce")
    return {"leftOfBell": True, "historyPreserved": True, "replayedOnReload": False, "animation": animated}


def check_settings_actions(page, api, output, label):
    navigate(page, "settings", "#steamAutoStart")
    assert page.locator('[data-act="saveSettings"]').count() == 0
    assert page.locator("#settingsSaveStatus").is_hidden()
    assert page.locator("#settingsSaveRetry").is_hidden()
    consent = page.locator("#steamAutoStart")
    assert not consent.is_checked(), "Steam started enabled without consent"
    sharing = page.locator("#skinSharingEnabled")
    assert sharing.is_checked(), "Existing shared-skin behaviour changed without a choice"
    start = len(api.actions)
    sharing.uncheck()
    consent.check()
    page.locator("#ram").fill("6144")
    wait_for_ui(page, "state.steamAutoStart === true && state.skinSharingEnabled === false && !state.autoMemory && state.memory === 6144")
    assert api.steam_auto_start is True
    assert api.skin_sharing_enabled is False
    assert api.general_settings["memory"] == "6144"
    writes = [row for row in api.actions[start:] if row["action"] == "settings"]
    assert writes and any(row.get("memory") == "6144" for row in writes), writes
    assert all(not {"mode", "clientId"}.intersection(row) for row in writes), writes
    assert page.locator("#settingsSaveStatus").is_hidden() and page.locator("#settingsSaveStatus").inner_text() == ""
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "settings", "#steamAutoStart")
    assert consent.is_checked(), "Saved Steam consent was lost on reload"
    assert not sharing.is_checked(), "Saved shared-skin opt-out was lost on reload"
    assert page.locator("#ram").input_value() == "6144", "Autosaved memory was lost on reload"
    consent.uncheck()
    page.locator("#ram").fill("")
    wait_for_ui(page, "state.steamAutoStart === false && state.autoMemory === true")
    assert api.steam_auto_start is False
    assert api.general_settings["memory"] == "auto"
    page.reload()
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "settings", "#steamAutoStart")
    assert not consent.is_checked() and not sharing.is_checked()
    assert page.locator("#ram").input_value() == ""
    assert page.locator("#settingsSaveStatus").is_hidden() and page.locator("#settingsSaveRetry").is_hidden()
    assert page.locator('[data-settings-section="uninstall"]').count() == 0
    page.locator(".settings-uninstall").wait_for()
    assert page.locator('[data-act="uninstallLauncher"]').is_disabled()
    assert page.locator("#settingsPanel").get_attribute("aria-labelledby") == "settingsGeneralTab"
    assert page.locator(".settings-uninstall").evaluate("""el => {
      const tabs=el.previousElementSibling, panel=document.querySelector('#settingsPanel');
      return tabs?.classList.contains('settings-tabs') && !el.nextElementSibling &&
        !el.closest('[role="tablist"], [role="tabpanel"]') &&
        el.getBoundingClientRect().bottom <= panel.getBoundingClientRect().top;
    }"""), "Uninstall must be an action after the settings tabs, outside the tablist"
    api.uninstall_available = True
    page.evaluate("refresh()")
    settle(page)
    button = page.locator('[data-act="uninstallLauncher"]')
    assert button.is_enabled()
    readable_surface(page, '[data-act="uninstallLauncher"]')
    assert button.inner_text() == "Удалить BlockHarbor"
    bounds = button.bounding_box()
    support = page.locator("#settingsSupportTab").bounding_box()
    if page.viewport_size["width"] >= 1200:
        assert bounds["x"] >= support["x"] + support["width"], (bounds, support)
        assert abs(bounds["y"] - support["y"]) < 12, (bounds, support)
    else:
        assert bounds["x"] >= support["x"] + support["width"] or bounds["y"] >= support["y"] + support["height"], (bounds, support)
    button.scroll_into_view_if_needed()
    geometry(page)
    page.screenshot(path=str(output / (label + "-uninstall-settings.png")))
    button.click()
    settle(page)
    assert sum(row["action"] == "uninstallLauncher" for row in api.actions) == 1
    assert page.evaluate("window.BlockHarborClosing === true")
    assert button.is_disabled() and page.locator("#uninstallStatus").is_visible()
    return {"consentDefaultOff": True, "consentPersisted": True, "skinSharingOptOutPersisted": True,
            "automaticGeneralSave": True, "memoryPersisted": 6144, "automaticMemoryPersisted": True,
            "partialWrites": writes, "nativeUninstallRequested": True, "uninstallBounds": bounds}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/blockharbor-ui-desktop"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    report = {"coverage": __doc__, "cases": []}
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            try:
                from smoke_ui_injection import run_injection_checks
                report["injection"] = run_injection_checks(browser, args.output / "injection")
                cases = [(*case, False) for case in DISPLAY_CASES] + [(1280, 720, 1, True), (1280, 720, 2, True)]
                for index, (width, height, scale, native) in enumerate(cases):
                    label = f"{width}x{height}-{int(scale * 100)}pct-" + ("native-fallback" if native else "classic")
                    case = {"label": label, "result": "FAIL", "stage": "start"}
                    report["cases"].append(case)
                    context = browser.new_context(viewport={"width": math.floor(width / scale), "height": math.floor(height / scale)}, device_scale_factor=scale, reduced_motion="reduce")
                    page, api = context.new_page(), DesktopAPI(native=native)
                    errors, popups, downloads = [], [], []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on("download", lambda download: downloads.append(download.suggested_filename))
                    context.on("page", lambda popup: popups.append(popup.url))
                    page.route("**/*", api.route)
                    page.add_init_script("""window.__pendingRequests=0; const original=fetch;
                      window.fetch=async (...args)=>{window.__pendingRequests++; try{return await original(...args);}finally{window.__pendingRequests--;}};""")
                    try:
                        page.goto(ORIGIN + "/?window=" + MARKER + "#" + TOKEN)
                        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                        settle(page)
                        check_shell(page, native)
                        page.locator(".brand").screenshot(path=str(args.output / (label + "-brand.png")))
                        case["stage"] = "live-layout"
                        case["layout"] = check_live_layout(page, api, args.output, label)
                        case["stage"] = "initial-settings-controls"
                        case["contentSecurityPolicy"] = check_style_policy(page)
                        case["initialSwatches"] = check_initial_swatches(page)
                        case["memoryStepper"] = check_memory_stepper(page, args.output, label)
                        if not native:
                            case["stage"] = "palettes"
                            case["palettes"] = check_palettes(page, api, args.output, label, index == 0)
                            case["stage"] = "home-color-correction"
                            case["homeColors"] = check_home_color_correction(page, api, args.output, label)
                            case["stage"] = "gallery"
                            case["gallery"] = check_gallery(page, api, args.output, label)
                            case["stage"] = "build-controls-and-profile"
                            case["buildControlsAndProfile"] = check_build_controls_and_profile(page, api, args.output, label)
                        case["stage"] = "download-dock"
                        case["dock"] = check_download_dock(page, api, args.output, label)
                        if not native:
                            case["stage"] = "notification-arrival"
                            case["notificationArrival"] = check_notification_arrival(page, api, args.output, label, index == 0)
                        case["stage"] = "window-controls"
                        case["zoomPrevention"] = check_shell_controls(page, api)
                        if not native:
                            case["stage"] = "settings-actions"
                            case["settingsActions"] = check_settings_actions(page, api, args.output, label)
                        assert not popups and not downloads, {"popups": popups, "downloads": downloads}
                        assert not errors and not api.errors, {"javascript": errors, "api": api.errors}
                        case["result"] = "PASS"
                        print("PASS: desktop UX " + label, flush=True)
                    except Exception as error:
                        case.update(error=str(error), traceback=traceback.format_exc())
                        page.screenshot(path=str(args.output / (label + "-FAIL.png")))
                        print("FAIL: desktop UX " + label + " / " + case["stage"] + ": " + str(error), flush=True)
                    finally:
                        case.update(javascriptErrors=errors, apiErrors=api.errors, actions=api.actions)
                        context.close()
            finally:
                browser.close()
    finally:
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not report["cases"] or any(case["result"] != "PASS" for case in report["cases"]):
        raise SystemExit("Desktop UI checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
