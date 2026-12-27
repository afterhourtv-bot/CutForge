//! Portable frame mapping and unbounded normalized RGBA float32 processing. No file access or JS imports.
#![cfg_attr(target_arch="wasm32", no_std)]

#[cfg(target_arch="wasm32")]
#[panic_handler]
fn abort(_: &core::panic::PanicInfo) -> ! { core::arch::wasm32::unreachable() }

/// Ranges are always [start, end). The output vector maps edit time to source.
pub fn edit(order: &mut [u32], len: usize, action: u32, a: usize, b: usize, arg: u32) -> usize {
    if len > order.len() || a >= b || b > len { return 0; }
    let count = b - a;
    match action {
        1 if count < len => { // ripple delete
            for i in b..len { order[i-count] = order[i]; }
            len-count
        },
        2 => { // trim
            for i in 0..count { order[i] = order[i+a]; }
            count
        },
        3 => { // reverse
            for i in 0..count/2 { order.swap(a+i,b-1-i); }
            len
        },
        4 => { // source frame replacement/hold
            for item in &mut order[a..b] { *item = arg; }
            len
        },
        5 if count <= order.len()-len => {
            for i in (a..len).rev() { order[i+count] = order[i]; }
            len+count
        },
        6 if (1..=16000).contains(&arg) => { // speed in thousandths
            let target = (count as u64*1000+arg as u64-1)/arg as u64;
            if target > (order.len()-len+count) as u64 { return 0; }
            let n = target as usize;
            let idx = |i:usize| a + (i as u64*arg as u64/1000) as usize;
            if n > count {
                for i in (b..len).rev() { order[i+ n-count] = order[i]; }
                for i in (0..n).rev() { order[a+i] = order[idx(i)]; }
            } else {
                for i in 0..n { order[a+i] = order[idx(i)]; }
                for i in b..len { order[i-count+n] = order[i]; }
            }
            len-count+n
        },
        _ => 0
    }
}

#[no_mangle]
pub extern "C" fn tween(a: f32, b: f32, t: f32, smooth: u32) -> f32 {
    let v = t.clamp(0.,1.);
    a + (b-a) * if smooth != 0 { v*v*(3.-2.*v) } else { v }
}

/// Grade normalized RGB without clamping or quantization. Alpha passes through.
/// Each invocation handles a row-aligned tile. The grain state carries to the next
/// tile and the vignette always uses full-frame coordinates.
pub fn grade_f32(pixels: &mut [f32], width: usize, height: usize, first_y: usize,
                 gain: f32, contrast: f32, sat: f32, temp: f32, vignette: f32,
                 grain: f32, mut state: u32) -> u32 {
    let Some(stride) = width.checked_mul(4) else { return state; };
    if width == 0 || height == 0 || pixels.is_empty() || pixels.len() % stride != 0
        || first_y >= height || pixels.len()/stride > height-first_y {
        return state;
    }
    // A neutral node is bit-preserving even for negative and over-range components.
    if gain == 1. && contrast == 1. && sat == 1. && temp == 0. && vignette == 0. && grain == 0. {
        return state;
    }
    let dx = 2. / width as f32;
    let dy = 2. / height as f32;
    let pivot = 107. / 255.;
    for (y, row) in pixels.chunks_exact_mut(stride).enumerate() {
        let yf = ((y+first_y) as f32 + 0.5) * dy - 1.;
        for (x, p) in row.chunks_exact_mut(4).enumerate() {
            let xf = (x as f32 + 0.5) * dx - 1.;
            let d = (xf*xf + yf*yf) * 0.5;
            let g = gain * (1. - vignette*d*d);
            let r = p[0] * (1. + temp * 0.25);
            let b = p[2] * (1. - temp * 0.25);
            let luma = r*0.2126 + p[1]*0.7152 + b*0.0722;
            state ^= state << 13; state ^= state >> 17; state ^= state << 5;
            let noise = ((state >> 16) as f32 / 65535. - 0.5) * (grain/255.);
            let apply = |v:f32| {
                let c = if sat == 1. { v } else { (v-luma)*sat+luma };
                if contrast == 1. { c*g+noise } else { (c*g-pivot)*contrast+pivot+noise }
            };
            p[0] = apply(r); p[1] = apply(p[1]); p[2] = apply(b);
        }
    }
    state
}

// This private scratch arena is reused synchronously. Host code copies all results
// before returning control. Explicit bounds checks protect both public entry points.
#[cfg(target_arch="wasm32")]
mod wasm {
    const MAX: usize = 4096*2160;
    static mut DATA: [u32;MAX] = [0;MAX];

    #[no_mangle]
    pub extern "C" fn scratch() -> *mut u32 { unsafe { core::ptr::addr_of_mut!(DATA).cast() } }
    #[no_mangle]
    pub extern "C" fn capacity() -> usize { MAX }
    #[no_mangle]
    pub extern "C" fn splice(n:usize, op:u32, a:usize, b:usize, arg:u32) -> usize {
        unsafe { super::edit(&mut *core::ptr::addr_of_mut!(DATA),n,op,a,b,arg) }
    }
    #[no_mangle]
    pub extern "C" fn process_f32(w: usize, h: usize, first_y: usize, rows: usize,
                                gain: f32, contrast: f32, sat: f32, temp: f32,
                                vignette: f32, grain: f32, state: u32) -> u32 {
        if w == 0 || h == 0 || w > MAX/h || first_y >= h || rows == 0
            || rows > h - first_y || w > MAX/4/rows {
            return 0;
        }
        // DATA is 4-byte aligned. Calls are non-reentrant, with no imports.
        let pixels = unsafe { core::slice::from_raw_parts_mut(scratch().cast(), w*rows*4) };
        super::grade_f32(pixels,w,h,first_y,gain,contrast,sat,temp,vignette,grain,state)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn frame_operations() {
        let mut a = [10,11,12,13,14,15,0,0,0,0];
        assert_eq!(edit(&mut a,6,1,1,3,0),4);
        assert_eq!(&a[..4], &[10,13,14,15]);
        assert_eq!(edit(&mut a,4,3,1,4,0),4);
        assert_eq!(edit(&mut a,4,5,1,3,0),6);
        assert_eq!(&a[..6], &[10,15,14,15,14,13]);
        assert_eq!(edit(&mut a,6,4,2,4,7),6);
        assert_eq!(&a[..6], &[10,15,7,7,14,13]);
        assert_eq!(edit(&mut a,6,2,2,5,0),3);
        assert_eq!(&a[..3], &[7,7,14]);
        assert_eq!(edit(&mut a,3,1,0,3,0),0);
    }
    #[test] fn speed_boundary() {
        let mut a = [0,1,2,3,4,5,6,7,8,9];
        assert_eq!(edit(&mut a,6,6,1,4,500),9);
        assert_eq!(&a[..9], &[0,1,1,2,2,3,3,4,5]);
        assert_eq!(edit(&mut a,9,6,1,7,2000),6);
        assert_eq!(&a[..6], &[0,1,2,3,4,5]);
        assert_eq!(edit(&mut a,6,6,0,6,50),0);
    }
    #[test] fn neutral_color_preserves_pixels() {
        let mut a = [-0.21, 0.401, 1.3, 0.58, 1., 0.8, 0., 0.12];
        let b = a;
        grade_f32(&mut a,2,1,0,1.,1.,1.,0.,0.,0.,0);
        assert_eq!(a,b);
        grade_f32(&mut a,2,1,0,1.,1.,0.,0.,0.,0.,0);
        assert_eq!(a[0],a[2]);
        assert_eq!(a[3],b[3]);
        assert_eq!(tween(1.,3.,0.5,1),2.);
    }
    #[test] fn highlights_and_negatives_recover() {
        let mut a = [-0.25,0.75,0.75001,1.];
        let original = a;
        grade_f32(&mut a,1,1,0,4.,1.,1.,0.,0.,0.,1);
        assert!(a[0]<0. && a[1]>1. && a[1]!=a[2]);
        grade_f32(&mut a,1,1,0,0.25,1.,1.,0.,0.,0.,1);
        assert_eq!(a, original);
    }
    #[test] fn tiled_and_full_frame_are_identical() {
        let mut full = [0.41; 64];
        let mut tiled = full;
        let state = grade_f32(&mut full,4,4,0,1.2,1.1,0.8,0.4,0.3,5.,17);
        let intermediate = grade_f32(&mut tiled[..32],4,4,0,1.2,1.1,0.8,0.4,0.3,5.,17);
        let last = grade_f32(&mut tiled[32..],4,4,2,1.2,1.1,0.8,0.4,0.3,5.,intermediate);
        assert_eq!(full,tiled);
        assert_eq!(state,last);
    }
}
