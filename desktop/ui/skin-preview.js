"use strict";

// Inputs have been normalized on the Rust side. No texture URLs, filesystem
// paths or raw drop content are passed to an image decoder in the WebView.
const SkinPreview = (() => {
  function surface(w, h) {
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    return canvas;
  }

  // Rust verifies the complete PNG. Before handing a status reply to the
  // browser, also bound the encoded length and IHDR without allocating pixels.
  const maxBytes = 32 * 1024 * 1024;
  function header(bytes, cape = false, importFile = false, ext = "png") {
    if (bytes.length < 24) return "INVALID_SKIN";
    const view = new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    let width, height;
    if (importFile && ext === "bmp") {
      if (bytes.length < 54 || view.getUint16(0) !== 0x424d) return "INVALID_SKIN";
      width = view.getUint32(18,true);
      height = Math.abs(view.getInt32(22,true));
    } else if (importFile && ext === "tga") {
      if (bytes[1] !== 0 || bytes[2] !== 2) return "INVALID_SKIN";
      width = view.getUint16(12,true);
      height = view.getUint16(14,true);
    } else {
      if (view.getUint32(0)!==0x89504e47 || view.getUint32(4)!==0x0d0a1a0a ||
          view.getUint32(8)!==13 || view.getUint32(12)!==0x49484452) return "INVALID_SKIN";
      width = view.getUint32(16);
      height = view.getUint32(20);
    }
    // Raw imports go only to Rust. The canvas only decodes verified,
    // integral-grid PNGs from the current profile.
    const grid=width>=64 && width<=2048 && width%64===0;
    const raw=importFile && width>=16 && width<=2048;
    if (raw && cape && width%22===0 && width<=22*32 && height===width/22*17) return "";
    if (!(grid || raw) || !(height*2===width || !cape && height===width)) return "SKIN_DIMENSIONS";
    return "";
  }
  async function texture(png,cape=false) {
    if (typeof png!=="string" || png.length<32 || png.length>4*Math.ceil(maxBytes/3)) return null;
    try {
      if (header(Uint8Array.from(atob(png.slice(0,32)),ch=>ch.charCodeAt(0)),cape)) return null;
      if (typeof Uint8Array.fromBase64==="function" && typeof createImageBitmap==="function") {
        const bytes=Uint8Array.fromBase64(png);
        if (bytes.length>maxBytes) return null;
        return await createImageBitmap(new Blob([bytes],{type:"image/png"}));
      }
      const image = new Image();
      image.src = "data:image/png;base64," + png;
      await image.decode();
      return image;
    } catch { return null; }
  }

  // Work on a display copy only. A slim texture is narrower than a classic
  // arm, including the top/bottom and the two sleeves. Sampling its fourth
  // column directly picks up the next face or a transparent gutter.
  function armAtlas(image, width) {
    const rgba = image.data;
    const out = new Uint32Array(rgba.buffer);
    const stride = image.width, scale = stride/64;
    const uv = (u,v) => scale*(v*stride+u);
    const old = image.height === 32*scale, right = uv(40,16), left = uv(32,48);
    const painted = i => rgba[4*i+3] !== 0;
    function present(start) {
      for (let y=4*scale; y<16*scale; y++) for (let x=0; x<16*scale; x++)
        if (painted(start+stride*y+x)) return true;
      return false;
    }
    const active = (old ? [right] : [right,left]).filter(present);
    // Require a painted back edge and empty gutters on both arms. This
    // distinguishes a slim export from a missing strip on one wide arm.
    const slim = !old && active.length && active.every(start => {
      let edge = false;
      for (let y=0; y<16*scale; y++) {
        const p = start+stride*y+scale*(y<4*scale ? 10 : 14);
        for(let x=0;x<2*scale;x++) if(painted(p+x)) return false;
        if (y>=4*scale && painted(p-1)) edge = true;
      }
      return edge;
    });
    const src = slim ? 3 : 4;
    // The usual case needs no second copy of the 16 MiB atlas.
    const original = src!==width || (!old && active.length===1) ? out.slice() : out;
    // Restore missing base texels from the closest painted texel on the
    // same face. Transparent sleeves and intentional black pixels survive.
    function fill(start, w, h, fallback) {
      let count=0;
      for (let y=0; y<h; y++) for (let x=0; x<w; x++) {
        const i = start+stride*y+x;
        if (painted(i)) {
          rgba[4*i+3] = 255;
          count++;
        }
      }
      if (count === w*h) return;
      if (!count) {
        for (let y=0; y<h; y++) for (let x=0; x<w; x++) {
          const i = start+stride*y+x;
          if (fallback !== undefined) out[i] = original[fallback];
          else rgba.set([183,140,110,255],4*i);
          rgba[4*i+3] = 255;
        }
        return;
      }
      const queue=new Uint32Array(w*h);
      count=0;
      for (let y=0; y<h; y++) for (let x=0; x<w; x++) {
        const i = start+stride*y+x;
        if (painted(i)) queue[count++]=i;
      }
      function copy(i, j) {
        if (painted(j)) return;
        out[j] = out[i];
        queue[count++]=j;
      }
      for (let n=0; n<count; n++) {
        const i = queue[n], x = (i-start)%stride, y = (i-start-x)/stride;
        if (x>0) copy(i,i-1);
        if (x+1<w) copy(i,i+1);
        if (y>0) copy(i,i-stride);
        if (y+1<h) copy(i,i+stride);
      }
    }
    function limb(from, to, overlay = false) {
      const mirror = from !== to;
      const fallback = [from+uv(5,14),from+uv(5,4),uv(12,14),uv(24,30)].find(painted);
      function face(x, u, top, sw, dw, h) {
        const start = to+uv(u,top);
        x*=scale;top*=scale;sw*=scale;dw*=scale;h*=scale;
        if (src !== width || mirror) {
          for (let y=0; y<h; y++) for (let i=0; i<dw; i++) {
            const px = Math.floor((i+.5)*sw/dw);
            out[start+stride*y+i] = original[from+stride*(top+y)+x+(mirror ? sw-1-px : px)];
          }
        }
        if (!overlay) fill(start,dw,h,fallback);
      }
      face(4,4,0,src,width,4);
      face(4+src,4+width,0,src,width,4);
      face(mirror ? 4+src : 0,0,4,4,4,12);
      face(4,4,4,src,width,12);
      face(mirror ? 0 : 4+src,4+width,4,4,4,12);
      face(8+src,8+width,4,src,width,12);
    }
    // A legacy image may also arrive padded to 64 × 64.
    limb(active.length===1 ? active[0] : right,right);
    if (!old) {
      limb(active.length===1 ? active[0] : left,left);
      if (src !== width)
        for (const sleeve of [uv(40,32),uv(48,48)]) limb(sleeve,sleeve,true);
    }
  }

  function parts(image, slim, outer) {
    const scale = image.width / 64;
    const old = image.height === 32 * scale;
    const arm = slim && !old ? 3 : 4;
    const sheet = surface(image.width, image.height);
    const g = sheet.getContext("2d", {willReadFrequently: true});
    g.drawImage(image, 0, 0);
    const atlas = g.getImageData(0,0,image.width,image.height);
    armAtlas(atlas,arm);
    g.putImageData(atlas,0,0);
    // Outer head pixels on old opaque sheets are unused in the legacy layout.
    const hat = outer && (!old || g.getImageData(32*scale, 0, 32*scale, 16*scale).data.some((n, i) => i % 4 === 3 && n < 128));
    function layer(u, v, w, h, depth, extra, mirror = false) {
      function crop(x, y, width, height, reverse) {
        x *= scale; y *= scale; width *= scale; height *= scale;
        const c = surface(width, height);
        const t = c.getContext("2d");
        if (reverse) {
          t.translate(width, 0);
          t.scale(-1, 1);
        }
        t.drawImage(sheet, x, y, width, height, 0, 0, width, height);
        if (outer && extra) t.drawImage(sheet, x + extra[0]*scale, y + extra[1]*scale, width, height, 0, 0, width, height);
        return c;
      }
      return {w, h, depth,
        front: crop(u + depth, v + depth, w, h, mirror),
        back: crop(u + 2 * depth + w, v + depth, w, h, mirror),
        edge: crop(mirror ? u + depth + w : u, v + depth, depth, h, mirror),
        top: crop(u + depth, v, w, depth, mirror)
      };
    }
    const overlay = !old && [0, 16];
    return {
      head: layer(0, 0, 8, 8, 8, hat && [32, 0]),
      body: layer(16, 16, 8, 12, 4, overlay),
      rightArm: layer(40, 16, arm, 12, 4, overlay),
      leftArm: old ? layer(40, 16, 4, 12, 4, null, true) : layer(32, 48, arm, 12, 4, [16, 0]),
      rightLeg: layer(0, 16, 4, 12, 4, overlay),
      leftLeg: old ? layer(0, 16, 4, 12, 4, null, true) : layer(16, 48, 4, 12, 4, [-16, 0]),
    };
  }

  function flat(ctx, p, back, scale) {
    const draw = (face,x,y) => ctx.drawImage(face,x*scale,y*scale);
    const side = back ? "back" : "front";
    draw(p.head[side], 4, 0);
    draw(p.body[side], 4, 8);
    draw((back ? p.leftArm : p.rightArm)[side], 4 - p.rightArm.w, 8);
    draw((back ? p.rightArm : p.leftArm)[side], 12, 8);
    draw((back ? p.leftLeg : p.rightLeg)[side], 4, 20);
    draw((back ? p.rightLeg : p.leftLeg)[side], 8, 20);
  }

  // Parallel projection of the six cuboids. Texture coordinates stay in
  // whole pixels, including 3 px slim arms, and both layers use the same UVs.
  function angled(ctx, p) {
    ctx.translate(4 * 12, 3.75 * 12);
    ctx.scale(12, 12);
    function cuboid(part, x, y, z, edge, top) {
      const px = x - z * .46;
      const py = y - x * .115 - z * .31;
      function face(image, a, b, c, d, tx, ty, tint) {
        ctx.save();
        ctx.transform(a, b, c, d, tx, ty);
        ctx.drawImage(image, 0, 0);
        if (tint) {
          ctx.fillStyle = tint;
          ctx.fillRect(0, 0, image.width, image.height);
        }
        ctx.restore();
      }
      if (edge) face(part.edge, .46, .31, 0, 1, px - part.depth * .46, py - part.depth * .31, "#02091858");
      if (top) face(part.top, 1, -.115, .46, .31, px - part.depth * .46, py - part.depth * .31, "#ffffff19");
      face(part.front, 1, -.115, 0, 1, px, py);
    }
    cuboid(p.leftLeg, 8, 20, 0);
    cuboid(p.rightLeg, 4, 20, 0, true);
    cuboid(p.leftArm, 12, 8, 0, false, true);
    cuboid(p.body, 4, 8, 0);
    cuboid(p.rightArm, 4 - p.rightArm.w, 8, 0, true, true);
    cuboid(p.head, 4, 0, -2, true, true);
  }

  function render(item, view = "angle", outer = true) {
    const canvas = view === "angle" ? surface(21 * 12, 36 * 12) : surface(16, 32);
    canvas.className = "skin-avatar skin-" + view;
    canvas.setAttribute("role", "img");
    canvas.ariaLabel = item.name || item.nick || "Minecraft";
    paintPortrait(canvas, item.png, item.model, view, outer);
    return canvas;
  }

  // Decode first. An invalid detail sheet or a late 64px fallback must
  // never erase a portrait that is already visible.
  async function paintPortrait(canvas, png, model, view = "front", outer = true) {
    const image=await texture(png);
    if (!image) return;
    try {
      // Wardrobe cards never need the entire 2048px sheet as a backing
      // store. Cap a retained portrait at 256×512; the model uses all pixels.
      const scale=Math.min(16,image.width/64);
      if (view === "angle" ? scale!==1 : canvas.width>16*scale) return;
      let atlas=image;
      if (image.width>64*scale) {
        atlas=surface(64*scale, image.height===image.width ? 64*scale : 32*scale);
        const g=atlas.getContext("2d");
        g.imageSmoothingEnabled=false;
        g.drawImage(image,0,0,atlas.width,atlas.height);
      }
      const p = parts(atlas, model === "slim", outer);
      if (view !== "angle" && canvas.width !== 16*scale) {
        canvas.width = 16*scale;
        canvas.height = 32*scale;
      }
      const ctx = canvas.getContext("2d");
      ctx.imageSmoothingEnabled = false;
      if (view === "angle") angled(ctx, p);
      else flat(ctx, p, view === "back", scale);
    } finally { image.close?.(); }
  }

  // Orthographic cuboids with a depth buffer. Rendering in the profile's
  // small canvas keeps this usable when WebView2 has no hardware 3D context.
  // Every face has its own UV orientation, including inside the moving limbs.
  function figure(skin, slim, cape) {
    function pixels(image) {
      const ctx = surface(image.width, image.height).getContext("2d", {willReadFrequently:true});
      ctx.drawImage(image, 0, 0);
      const data=ctx.getImageData(0, 0, image.width, image.height);
      ctx.canvas.width=0;
      return data;
    }
    const sheet = pixels(skin), old = skin.height*2 === skin.width;
    const width = slim && !old ? 3 : 4;
    armAtlas(sheet,width);
    const atlas = sheet.data;
    const parts = [];
    function box(u, v, w, h, d, x, y, z, pivot, swing, overlay, mirror = false, cloak = false) {
      const texture = cloak ? pixels(cape).data : atlas;
      const stride = cloak ? cape.width : skin.width, density = stride/64;
      const part = {x, y, z, pivot, swing, cloak, texture, surfaces:[]};
      function layer(u, v, grow) {
        const a = w / 2 + grow, b = d / 2 + grow, top = -grow, bottom = h + grow;
        const vertex = [
          [-a,top,-b],[a,top,-b],[a,top,b],[-a,top,b],
          [-a,bottom,-b],[a,bottom,-b],[a,bottom,b],[-a,bottom,b]
        ];
        const faces = [];
        function face(p, q, r, s, t, tw, th, shade) {
          const ux = (u+s)*density, vy = (v+t)*density;
          tw*=density; th*=density;
          // Cull wholly transparent outer faces once when the skin changes.
          if (grow) {
            let visible = false;
            for (let j = vy; !visible && j < vy+th; j++)
              for (let i = ux; i < ux+tw; i++)
                if (texture[4*(j*stride+i)+3]) { visible = true; break; }
            if (!visible) return;
          }
          faces.push({p, q, r, ux, vy, tw, th, shade, stride});
        }
        face(3,2,7, d,d,w,h,1);
        face(1,0,5, d*2+w,d,w,h,.95);
        face(0,3,4, mirror ? d+w : 0,d,d,h,.8);
        face(2,1,6, mirror ? 0 : d+w,d,d,h,.86);
        face(0,1,3, d,0,w,d,1.06);
        face(7,6,4, d+w,0,w,d,.65);
        if (faces.length) part.surfaces.push({vertex, faces, mirror});
      }
      layer(u, v, 0);
      if (overlay) layer(overlay[0], overlay[1], h === 8 ? .5 : .25);
      parts.push(part);
    }
    let hat=!old;
    for (let y=0; !hat && y<skin.width/4; y++) {
      for (let x=skin.width/2; x<skin.width; x++) {
        if (atlas[(y*skin.width+x)*4+3]<128) { hat=true; break; }
      }
    }
    box(0,0,8,8,8, 0,0,0,8,0, hat && [32,0]);
    box(16,16,8,12,4, 0,8,0,0,0, !old && [16,32]);
    box(40,16,width,12,4, -4-width/2,8,0,2,-.57, !old && [40,32]);
    box(old?40:32,old?16:48,width,12,4, 4+width/2,8,0,2,.57, !old && [48,48],old);
    box(0,16,4,12,4, -2,20,0,0,.61, !old && [0,32]);
    box(old?0:16,old?16:48,4,12,4, 2,20,0,0,-.61, !old && [0,48],old);
    // The visible back of a cape is the 10 × 16 panel starting at (1,1).
    if (cape) box(0,0,10,16,1, 0,8,-2.85,0,0,null,false,true);
    return parts;
  }

  function renderer(canvas, parts) {
    const w = canvas.width, h = canvas.height;
    const ctx = canvas.getContext("2d"), buffer = ctx.createImageData(w,h);
    const rgba = buffer.data, depths = new Float32Array(w*h);
    // Invert the projection of each visible parallelogram once. At each
    // sample the same two coordinates interpolate depth and atlas position.
    function draw(a,b,c,face,tex,mirror) {
      const dx = b[0]-a[0], dy = b[1]-a[1], dz = b[2]-a[2];
      const ex = c[0]-a[0], ey = c[1]-a[1], ez = c[2]-a[2];
      const det = dx*ey-dy*ex;
      if (det <= .001) return;
      const x0 = Math.max(0,Math.floor(a[0]+Math.min(0,dx)+Math.min(0,ex)));
      const y0 = Math.max(0,Math.floor(a[1]+Math.min(0,dy)+Math.min(0,ey)));
      const x1 = Math.min(w,Math.ceil(a[0]+Math.max(0,dx)+Math.max(0,ex)));
      const y1 = Math.min(h,Math.ceil(a[1]+Math.max(0,dy)+Math.max(0,ey)));
      const du = ey/det, dv = -dy/det, x = x0+.5-a[0];
      const {ux,vy,tw,th,shade,stride} = face;
      for (let row=y0; row<y1; row++) {
        const y = row+.5-a[1];
        let u=x*du-y*ex/det, v=x*dv+y*dx/det;
        for (let col=x0; col<x1; col++, u+=du, v+=dv) {
          if (u<0 || v<0 || u>=1 || v>=1) continue;
          const index = row*w+col, depth = a[2]+u*dz+v*ez;
          if (depth <= depths[index]) continue;
          const i = Math.floor(u*tw), j = Math.floor(v*th);
          const source = 4*((vy+j)*stride+ux+(mirror ? tw-1-i : i));
          const alpha = tex[source+3];
          if (!alpha) continue;
          depths[index]=depth;
          const out = index*4;
          if (alpha === 255 || !rgba[out+3]) {
            rgba[out] = shade*tex[source];
            rgba[out+1] = shade*tex[source+1];
            rgba[out+2] = shade*tex[source+2];
            rgba[out+3] = alpha;
          } else {
            const under = rgba[out+3]*(1-alpha/255), weight=alpha+under;
            for (let k=0; k<3; k++)
              rgba[out+k]=(shade*tex[source+k]*alpha+rgba[out+k]*under)/weight;
            rgba[out+3]=weight;
          }
        }
      }
    }
    return (angle, tilt, phase, walking, outer, zoom, panX, panY) => {
      const unit = Math.min(w/280,h/380);
      const scale = 10*unit*zoom;
      const yaw = angle*Math.PI/180, sy=Math.sin(yaw), cy=Math.cos(yaw);
      const st=Math.sin(tilt), ct=Math.cos(tilt);
      const step = walking ? Math.sin(phase) : 0;
      // Lift the torso as the supporting foot passes under the hip.
      const rise = walking ? .28*Math.cos(phase*2) : 0;
      rgba.fill(0);
      depths.fill(-Infinity);
      for (let overlay=0; overlay<=(outer ? 1 : 0); overlay++) for (const part of parts) {
        const layer = part.surfaces[overlay];
        if (!layer) continue;
        const rotation = part.cloak ? (walking ? -.48-.12*Math.sin(phase*2-.7) : -.17) : part.swing*step;
        const cs=Math.cos(rotation), sn=Math.sin(rotation);
        const points = layer.vertex.map(([x,y,z]) => {
          // Rotate the outer face of the cape to the back of the torso.
          if (part.cloak) { x=-x; z=-z; }
          y-=part.pivot;
          const bx=part.x+x;
          const by=part.y+part.pivot+y*cs-z*sn-16-rise;
          const bz=part.z+z*cs+y*sn;
          const depth=bz*cy-bx*sy;
          return [w/2+unit*panX+scale*(bx*cy+bz*sy),h/2+unit*panY+scale*(by*ct+depth*st),depth*ct-by*st];
        });
        for (const face of layer.faces)
          draw(points[face.p],points[face.q],points[face.r],face,part.texture,layer.mirror);
      }
      ctx.putImageData(buffer,0,0);
    };
  }

  // Exactly one interactive preview. Wardrobe cards and Steam thumbnails
  // remain static. No RAF is kept while idle, hidden or off the profile page.
  const frontYaw = 5;
  function interactive(item, cape, walk, layer, pose = {}, previousCanvas, canonicalCape, fetchDetail={}) {
    const canvas = surface(280,380);
    canvas.className = "skin-avatar skin-model";
    canvas.tabIndex = 0;
    canvas.setAttribute("role","slider");
    canvas.setAttribute("aria-label","Поворот персонажа");
    canvas.setAttribute("aria-describedby","skinTurnHint");
    canvas.setAttribute("aria-valuemin","0");
    canvas.setAttribute("aria-valuemax","359");
    const events = new AbortController(), options = {signal:events.signal};
    let {yaw=frontYaw, tilt=.13, walkTime=0, walking=false, outer=true, zoom=1, panX=0, panY=0} = pose;
    let drag=null, frame=0, previous=0, visible=true, dirty=true, paint, parts;
    // Fit the original full-length framing inside the *entire* viewport.
    // Expand the raster along its spare axis instead of clipping zoomed
    // shoulders or legs to the original portrait bitmap.
    function fit(width,height) {
      if (width<1 || height<1) return;
      const resolution=Math.min(Math.max(window.devicePixelRatio || 1,280/width,380/height),2048/width,1024/height);
      const w=2*Math.max(1,Math.round(width*resolution/2));
      const h=2*Math.max(1,Math.round(height*resolution/2));
      if (w===canvas.width && h===canvas.height) return;
      canvas.width=w;
      canvas.height=h;
      if (previousCanvas) {
        const previous = canvas.getContext("2d");
        previous.imageSmoothingEnabled = false;
        previous.drawImage(previousCanvas,0,0,w,h);
      }
      if (parts) {
        paint=renderer(canvas,parts);
        paint(yaw,tilt,walkTime,walking,outer,zoom,panX,panY);
        dirty=false;
      }
    }
    if (previousCanvas) {
      canvas.width=previousCanvas.width; canvas.height=previousCanvas.height;
      canvas.getContext("2d").drawImage(previousCanvas,0,0);
    }
    const viewport=new ResizeObserver(([entry])=>fit(entry.contentRect.width,entry.contentRect.height));
    viewport.observe(canvas);
    window.addEventListener("harbor-pixel-ratio", () => {
      viewport.disconnect();
      viewport.observe(canvas);
    }, options);
    function schedule() {
      if (paint && !frame && visible && !document.hidden && canvas.isConnected)
        frame=requestAnimationFrame(tick);
    }
    function tick(now) {
      frame=0;
      if (!visible || document.hidden || !canvas.isConnected) return;
      if (dirty || walking && now-previous >= 31) {
        if (walking && previous) walkTime+=Math.min(80,now-previous)*.0066;
        previous=now;
        paint(yaw,tilt,walkTime,walking,outer,zoom,panX,panY);
        dirty=false;
      }
      if (walking) schedule();
    }
    function rotate(angle, pitch) {
      yaw = (angle%360+360)%360;
      tilt = Math.max(-.48,Math.min(.52,pitch));
      canvas.setAttribute("aria-valuenow",String(Math.floor(yaw)));
      dirty=true;
      schedule();
    }
    rotate(yaw,tilt);
    // Keep the point under the cursor in place. Zooming back to the
    // original size always centres the model, including after a rotation.
    function magnify(factor, x=0, y=0) {
      // Leave enough zoom to inspect single 32× texels even on a
      // standard-density monitor. Keep the existing range for small skins.
      const maximum=Math.max(2.4,Math.max(skin?.width || 0,cloak?.width || 0)/512);
      const next=Math.max(.65,Math.min(maximum,zoom*factor));
      if (next===zoom) return;
      const limit = Math.max(0,next-1);
      function anchor(previous, cursor, bound) {
        const value=cursor+(previous-cursor)*next/zoom;
        return Math.max(-bound*limit,Math.min(bound*limit,value));
      }
      panX=anchor(panX,x,84);
      panY=anchor(panY,y,380*.43);
      zoom=next;
      dirty=true;
      schedule();
    }
    canvas.addEventListener("wheel", event => {
      if (!event.deltaY || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      const rect=canvas.getBoundingClientRect();
      const pixels=event.deltaY*(event.deltaMode===1 ? 16 : event.deltaMode===2 ? 120 : 1);
      const unit=Math.min(rect.width/280,rect.height/380);
      if (unit>0) magnify(Math.exp(-.0016*Math.max(-160,Math.min(160,pixels))),
        (event.clientX-rect.left-rect.width/2)/unit,
        (event.clientY-rect.top-rect.height/2)/unit);
    }, {...options, passive:false});
    canvas.onpointerdown = event => {
      if (event.button!==0 || drag) return;
      canvas.setPointerCapture(event.pointerId);
      drag={id:event.pointerId,x:event.clientX,y:event.clientY,yaw,tilt};
    };
    canvas.onpointermove = event => {
      if (drag && drag.id===event.pointerId)
        rotate(drag.yaw+(event.clientX-drag.x)*1.5,drag.tilt+(event.clientY-drag.y)*.009);
    };
    canvas.onlostpointercapture = canvas.onpointercancel = () => {drag=null;};
    canvas.onkeydown = event => {
      switch (event.key) {
        case "ArrowLeft": rotate(yaw-15,tilt); break;
        case "ArrowRight": rotate(yaw+15,tilt); break;
        case "ArrowUp": rotate(yaw,tilt+.065); break;
        case "ArrowDown": rotate(yaw,tilt-.065); break;
        case "Home": zoom=1; panX=panY=0; rotate(frontYaw,.13); break;
        case "+": case "=": magnify(1.2); break;
        case "-": magnify(1/1.2); break;
        case "End": rotate(180,0); break;
        case " ": if (!event.repeat) walk.click(); break;
        default: return;
      }
      event.preventDefault();
    };
    function syncButton() {
      walk.setAttribute("aria-pressed",String(walking));
      walk.querySelector("i").outerHTML=ic(walking?"pause":"play");
    }
    syncButton();
    layer.setAttribute("aria-pressed",String(outer));
    layer.addEventListener("click", () => {
      outer=!outer;
      layer.setAttribute("aria-pressed",String(outer));
      dirty=true;
      schedule();
    }, options);
    walk.addEventListener("click", () => {
      walking=!walking;
      previous=0;
      walkTime=0;
      dirty=true;
      syncButton();
      schedule();
    }, options);
    const observer = new IntersectionObserver(([entry]) => {
      visible=entry.isIntersecting;
      previous=0;
      if (visible && (walking || dirty)) schedule();
    });
    observer.observe(canvas);
    document.addEventListener("visibilitychange", () => {
      previous=0;
      if (!document.hidden && (walking || dirty)) schedule();
    },options);
    let slim = item.model === "slim", skin, cloak;
    function rebuild() {
      parts=figure(skin,slim,cloak);
      paint=renderer(canvas,parts);
      // Commit the first complete frame in the texture task, including
      // when the next animation frame is delayed by a hidden window.
      paint(yaw,tilt,walkTime,walking,outer,zoom,panX,panY);
      dirty=false;
      if (walking) schedule();
    }
    async function load(value, fallback, accessory) {
      const image = await texture(value,accessory);
      if (image || events.signal.aborted || !fallback || fallback === value) return image;
      return texture(fallback,accessory);
    }
    function release() {
      skin?.close?.();
      cloak?.close?.();
      skin=cloak=paint=parts=null;
    }
    // Draw the compatible texture immediately, then fetch large originals
    // serially. Only the active controller can commit a late response.
    async function upgrade(read, accessory) {
      if (!read || events.signal.aborted) return;
      try {
        const source = await read();
        if (events.signal.aborted) return;
        const image=await texture(source,accessory);
        if (!image) return;
        if (events.signal.aborted) { image.close?.(); return; }
        if (accessory) { cloak?.close?.(); cloak=image; }
        else { skin?.close?.(); skin=image; }
        if (skin) rebuild();
      } catch { /* The compatible surface stays visible. */ }
    }
    Promise.all([load(item.detail || item.png,item.png,false),
      cape ? load(cape,canonicalCape,true) : null]).then(async images => {
      if (events.signal.aborted) { for (const im of images) im?.close?.(); return; }
      previousCanvas=null;
      [skin,cloak]=images;
      if (skin) rebuild();
      else canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
      await upgrade(fetchDetail.skin,false);
      await upgrade(fetchDetail.cape,true);
    });
    function setModel(model) {
      if (slim === (model === "slim")) return;
      slim = model === "slim";
      // A switch before the first decode is applied by its completion.
      if (skin) rebuild();
    }
    return {canvas, setModel, poseFor(next) {
      // Keep the camera during a fitting. Show the clothing layer on a
      // different skin, preserving the layer toggle for a cape or arm edit.
      return {yaw,tilt,walkTime,walking,outer:(next.detailId || next.detail || next.png) === (item.detailId || item.detail || item.png) ? outer : true,zoom,panX,panY};
    }, dispose() {
      events.abort();
      release();
      observer.disconnect();
      viewport.disconnect();
      cancelAnimationFrame(frame);
      canvas.onpointerdown=canvas.onpointermove=canvas.onpointercancel=canvas.onlostpointercapture=canvas.onkeydown=null;
    }};
  }

  return {render, interactive, paintPortrait, header, maxBytes};
})();
