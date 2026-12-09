//! Offscreen renderer for the macOS integration test. It uses the desktop app's egui painter.
use eframe::{
    egui, egui_glow,
    glow::{self, HasContext},
};
use image::RgbaImage;
use std::{
    ffi::{CString, c_void},
    ptr,
    sync::Arc,
};

#[link(name = "OpenGL", kind = "framework")]
unsafe extern "C" {
    fn CGLChoosePixelFormat(
        attributes: *const i32,
        format: *mut *mut c_void,
        count: *mut i32,
    ) -> i32;
    fn CGLCreateContext(format: *mut c_void, shared: *mut c_void, context: *mut *mut c_void)
    -> i32;
    fn CGLDestroyPixelFormat(format: *mut c_void) -> i32;
    fn CGLDescribePixelFormat(
        format: *mut c_void, screen: i32, attribute: i32, value: *mut i32,
    ) -> i32;
    fn CGLGetVirtualScreen(context: *mut c_void, screen: *mut i32) -> i32;
    fn CGLSetCurrentContext(context: *mut c_void) -> i32;
    fn CGLDestroyContext(context: *mut c_void) -> i32;
}

unsafe extern "C" {
    fn dlsym(handle: *mut c_void, symbol: *const std::ffi::c_char) -> *mut c_void;
}

pub(crate) struct Offscreen {
    context: *mut c_void,
    gl: Arc<glow::Context>,
    painter: egui_glow::Painter,
    framebuffer: glow::Framebuffer,
    buffer: glow::Renderbuffer,
    size: [u32; 2],
    accelerated: bool,
}

pub(crate) struct Submission {
    pub tessellated: std::time::Instant,
    pub painted: std::time::Instant,
    pub flushed: std::time::Instant,
}

impl Offscreen {
    pub fn new(size: [u32; 2]) -> Self {
        unsafe {
            // kCGLPFAOpenGLProfile / kCGLOGLPVersion_3_2_Core, then
            // kCGLPFAAllowOfflineRenderers for test processes without a display.
            let mut pixel_format = ptr::null_mut();
            let mut count = 0;
            // Try the accelerated renderer first. A background session can
            // expose only the software renderer, which is measured separately.
            let accelerated_attributes = [99, 0x3200, 96, 73, 0];
            if CGLChoosePixelFormat(accelerated_attributes.as_ptr(), &mut pixel_format, &mut count) != 0
                || pixel_format.is_null()
                || count == 0
            {
                if !pixel_format.is_null() {
                    CGLDestroyPixelFormat(pixel_format);
                    pixel_format = ptr::null_mut();
                }
                let attributes = [99, 0x3200, 96, 0];
                assert_eq!(CGLChoosePixelFormat(attributes.as_ptr(), &mut pixel_format, &mut count), 0);
                assert!(count > 0 && !pixel_format.is_null());
            }
            let mut context = ptr::null_mut();
            assert_eq!(
                CGLCreateContext(pixel_format, ptr::null_mut(), &mut context),
                0
            );
            let mut screen = 0;
            let mut accelerated = 0;
            assert_eq!(CGLGetVirtualScreen(context, &mut screen), 0);
            // kCGLPFAAccelerated is a property of the selected virtual screen.
            assert_eq!(CGLDescribePixelFormat(pixel_format, screen, 73, &mut accelerated), 0);
            CGLDestroyPixelFormat(pixel_format);
            assert_eq!(CGLSetCurrentContext(context), 0);
            let gl = Arc::new(glow::Context::from_loader_function(|name| {
                let name = CString::new(name).unwrap();
                dlsym(-2_isize as *mut c_void, name.as_ptr())
            }));
            let painter = egui_glow::Painter::new(gl.clone(), "", None, false).unwrap();
            let framebuffer = gl.create_framebuffer().unwrap();
            let buffer = gl.create_renderbuffer().unwrap();
            gl.bind_framebuffer(glow::FRAMEBUFFER, Some(framebuffer));
            gl.bind_renderbuffer(glow::RENDERBUFFER, Some(buffer));
            gl.renderbuffer_storage(
                glow::RENDERBUFFER,
                glow::RGBA8,
                size[0] as i32,
                size[1] as i32,
            );
            gl.framebuffer_renderbuffer(
                glow::FRAMEBUFFER,
                glow::COLOR_ATTACHMENT0,
                glow::RENDERBUFFER,
                Some(buffer),
            );
            assert_eq!(
                gl.check_framebuffer_status(glow::FRAMEBUFFER),
                glow::FRAMEBUFFER_COMPLETE
            );
            Self {
                context,
                gl,
                painter,
                framebuffer,
                buffer,
                size,
                accelerated: accelerated != 0,
            }
        }
    }

    /// Disable the caret in the paint style so even overlapping glyph pixels are
    /// compared. Input focus and the logical caret still work normally.
    pub fn hide_caret(ctx: &egui::Context) {
        ctx.style_mut(|style| style.visuals.text_cursor.stroke = egui::Stroke::NONE);
    }

    pub fn renderer(&self) -> String {
        unsafe { self.gl.get_parameter_string(glow::RENDERER) }
    }

    pub fn accelerated(&self) -> bool {
        self.accelerated
    }

    pub fn render(&mut self, ctx: &egui::Context, output: egui::FullOutput) -> RgbaImage {
        self.render_with_submission(ctx, output).0
    }

    pub fn submit(
        &mut self,
        ctx: &egui::Context,
        output: egui::FullOutput,
    ) -> Submission {
        assert_eq!(output.pixels_per_point, 1.0, "comparison regions are at 1x");
        let primitives = ctx.tessellate(output.shapes, output.pixels_per_point);
        let tessellated = std::time::Instant::now();
        self.painter.clear(self.size, [1.0; 4]);
        self.painter.paint_and_update_textures(
            self.size,
            output.pixels_per_point,
            &primitives,
            &output.textures_delta,
        );
        let painted = std::time::Instant::now();
        unsafe { self.gl.flush() };
        Submission { tessellated, painted, flushed: std::time::Instant::now() }
    }

    pub fn render_with_submission(
        &mut self,
        ctx: &egui::Context,
        output: egui::FullOutput,
    ) -> (RgbaImage, Submission) {
        let submitted = self.submit(ctx, output);
        let [width, height] = self.size;
        let mut data = vec![0; (width * height * 4) as usize];
        unsafe {
            self.gl.read_pixels(
                0,
                0,
                width as i32,
                height as i32,
                glow::RGBA,
                glow::UNSIGNED_BYTE,
                glow::PixelPackData::Slice(Some(&mut data)),
            );
        }
        (image::imageops::flip_vertical(&RgbaImage::from_raw(width, height, data).unwrap()), submitted)
    }
}

impl Drop for Offscreen {
    fn drop(&mut self) {
        unsafe {
            self.painter.destroy();
            self.gl.delete_renderbuffer(self.buffer);
            self.gl.delete_framebuffer(self.framebuffer);
            CGLSetCurrentContext(ptr::null_mut());
            CGLDestroyContext(self.context);
        }
    }
}
