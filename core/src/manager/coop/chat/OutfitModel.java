package org.blockharbor.widget;

import java.util.Arrays;

/**
 * Small orthographic renderer for menu versions without PlayerSkinWidget.
 * Cuboids use Minecraft's 64-unit UV net. Shade, depth test and sample each
 * visible face in model space. The native widget only displays the current
 * framebuffer, so no change of GL state, player entity or active world is needed.
 */
final class OutfitModel {
    final int width, height;
    final int[] rgba;
    final double[] depth;
    private double cos,sin,scale;
    private static final double PITCH=.115;
    private static final double CY=Math.cos(PITCH), SY=Math.sin(PITCH);
    private final LegacySkins.Pixels skin;

    OutfitModel(int w,int h,LegacySkins.Pixels pixels) {
        if(w<=0 || h<=0 || w>128 || h>224) throw new IllegalArgumentException();
        width=w;
        height=h;
        rgba=new int[w*h];
        depth=new double[w*h];
        skin=pixels;
    }

    private double[] project(double x,double y,double z) {
        double d=cos*z-sin*x;
        return new double[]{width*.5+scale*(cos*x+sin*z),
                height*.5+scale*((y-16)*CY+d*SY),d*CY-(y-16)*SY};
    }

    // Orthogonal local axes, transformed by the shared camera. A face's
    // projected pixel centres are mapped back to UVs without interpolation.
    private void face(int[] pixels,int u,int v,int tw,int th,int light,
            double[] p,double[] q,double[] r) {
        double ux=q[0]-p[0],uy=q[1]-p[1],vx=r[0]-p[0],vy=r[1]-p[1];
        double det=ux*vy-vx*uy;
        if(det<1e-5) return;
        int left=Math.max(0,(int)Math.floor(p[0]+Math.min(0,ux)+Math.min(0,vx)));
        int right=Math.min(width,(int)Math.ceil(p[0]+Math.max(0,ux)+Math.max(0,vx)));
        int top=Math.max(0,(int)Math.floor(p[1]+Math.min(0,uy)+Math.min(0,vy)));
        int bottom=Math.min(height,(int)Math.ceil(p[1]+Math.max(0,uy)+Math.max(0,vy)));
        for(int y=top;y<bottom;y++) for(int x=left;x<right;x++) {
            double dx=x+.5-p[0],dy=y+.5-p[1];
            double a=(dx*vy-dy*vx)/det,b=(dy*ux-dx*uy)/det;
            if(a<0 || b<0 || a>=1 || b>=1) continue;
            int k=y*width+x;
            double z=p[2]+a*(q[2]-p[2])+b*(r[2]-p[2]);
            if(z<depth[k]) continue;
            int color=pixels[(v+(int)(b*th))*64+u+(int)(a*tw)];
            int alpha=color>>>24;
            if(alpha==0) continue;
            int old=rgba[k];
            int shade=alpha*light,rest=(255-alpha)*256;
            int red=(((color>>16)&255)*shade+((old>>16)&255)*rest)/65280;
            int green=(((color>>8)&255)*shade+((old>>8)&255)*rest)/65280;
            int blue=((color&255)*shade+(old&255)*rest)/65280;
            rgba[k]=0xff000000 | red<<16 | green<<8 | blue;
            depth[k]=z;
        }
    }

    private void part(int u,int v,double x,double y,double z,int w,int h,int d,double inflate,
            double swing,boolean cloak) {
        double l=x-w*.5-inflate,r=x+w*.5+inflate;
        double t=y-inflate,b=y+h+inflate;
        double f=z+d*.5+inflate,k=z-d*.5-inflate;
        double[] a=project(l,t,f),c=project(r,t,f),e=project(l,b,f+swing),g=project(r,b,f+swing);
        double[] j=project(l,t,k),m=project(r,t,k),n=project(l,b,k+swing),o=project(r,b,k+swing);
        int[] tex=cloak ? skin.cape : skin.pixels;
        face(tex,u+d+(cloak?w+d:0),v+d,w,h,250,a,c,e);
        face(tex,u+d+(cloak?0:w+d),v+d,w,h,243,m,j,o);
        face(tex,u,v+d,d,h,193,j,a,n);
        face(tex,u+w+d,v+d,d,h,205,c,m,g);
        face(tex,u+d,v,w,d,256,j,m,a);
        face(tex,u+d+w,v,w,d,170,e,g,n);
    }

    void draw(double yaw,double swing) {
        Arrays.fill(rgba,0);
        Arrays.fill(depth,Double.NEGATIVE_INFINITY);
        cos=Math.cos(yaw);
        sin=Math.sin(yaw);
        scale=Math.min(width/19.,height/34.3);
        if(skin.cape!=null) part(0,0,0,8,-2.9,10,16,1,0,-3.6,true);
        int arm="slim".equals(skin.type)?3:4;
        for(int layer=0;layer<=1;layer++) {
            double s=.21*layer;
            part(16,16+layer*16,0,8,0,8,12,4,s,0,false);
            part(40,16+layer*16,-4-arm*.5,8,0,arm,12,4,s,swing,false);
            part(32+layer*16,48,4+arm*.5,8,0,arm,12,4,s,-swing,false);
            part(0,16+layer*16,-2,20,0,4,12,4,s,-swing*.5,false);
            part(16-layer*16,48,2,20,0,4,12,4,s,swing*.5,false);
            part(layer*32,0,0,0,0,8,8,8,s*2,0,false);
        }
    }
}
