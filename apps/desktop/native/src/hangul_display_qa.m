#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    uint64_t body;
    uint64_t cursor;
} GitDocPaintRevisions;

typedef NS_ENUM(uint8_t, GitDocDrawableResult) {
    GitDocDrawableUnavailable = 0,
    GitDocDrawableMismatch = 1,
    GitDocDrawableCallback = 2,
};

extern uint64_t gitdoc_hangul_display_surface(void);
extern uint64_t gitdoc_hangul_display_attempt(uint64_t surface, GitDocPaintRevisions *revisions);
extern void gitdoc_hangul_display_result(uint64_t surface, uint64_t frame,
                                         GitDocPaintRevisions revisions, GitDocDrawableResult result,
                                         double presented_time);

@interface GitDocQAMetalLayer : CAMetalLayer
@property(nonatomic) uint64_t qaSurface;
@end

@implementation GitDocQAMetalLayer
- (id<CAMetalDrawable>)nextDrawable {
    const uint64_t surface = self.qaSurface;
    GitDocPaintRevisions revisions = {0, 0};
    const uint64_t frame = gitdoc_hangul_display_attempt(surface, &revisions);
    id<CAMetalDrawable> drawable = [super nextDrawable];
    if (frame != 0) {
        if (drawable == nil) {
            gitdoc_hangul_display_result(surface, frame, revisions, GitDocDrawableUnavailable, 0.0);
        } else if (drawable.layer != self) {
            gitdoc_hangul_display_result(surface, frame, revisions, GitDocDrawableMismatch, 0.0);
        } else {
            // Return the same drawable to wgpu for rendering and presentation.
            // Capture identity without keeping the drawable alive in its own block.
            const uintptr_t address = (uintptr_t)(__bridge const void *)drawable;
            const NSUInteger drawableID = drawable.drawableID;
            [drawable addPresentedHandler:^(id<MTLDrawable> presented) {
                if ((uintptr_t)(__bridge const void *)presented != address
                    || presented.drawableID != drawableID) {
                    gitdoc_hangul_display_result(surface, frame, revisions, GitDocDrawableMismatch, 0.0);
                    return;
                }
                gitdoc_hangul_display_result(surface, frame, revisions, GitDocDrawableCallback,
                                             presented.presentedTime);
            }];
        }
    }
    return drawable;
}
@end

void *gitdoc_hangul_display_new_layer(void) {
    GitDocQAMetalLayer *layer = [GitDocQAMetalLayer layer];
    layer.qaSurface = gitdoc_hangul_display_surface();
    return (__bridge_retained void *)layer;
}

// Environment control: a document-free AppKit window whose layer-backed view
// uses a CAMetalLayer backing layer, like the editor window. It separates a
// session that never reports Metal presentation times from an editor defect.
typedef struct {
    uint32_t frames;
    uint32_t device;
    uint32_t unavailable;
    uint32_t callbacks;
    uint32_t positive;
    uint32_t zero;
    uint32_t invalid;
    uint32_t ordered;
    uint32_t visible;
} GitDocProbeSummary;

@interface GitDocProbeView : NSView
@end

@implementation GitDocProbeView
- (BOOL)wantsUpdateLayer {
    return YES;
}
- (CALayer *)makeBackingLayer {
    return [CAMetalLayer layer];
}
@end

static void gitdoc_probe_pump(NSApplication *app, NSTimeInterval seconds) {
    NSDate *until = [NSDate dateWithTimeIntervalSinceNow:seconds];
    for (;;) {
        NSEvent *event = [app nextEventMatchingMask:NSEventMaskAny
                                          untilDate:until
                                             inMode:NSDefaultRunLoopMode
                                            dequeue:YES];
        if (event == nil) {
            return;
        }
        [app sendEvent:event];
    }
}

GitDocProbeSummary gitdoc_hangul_display_probe(uint32_t frames) {
    GitDocProbeSummary summary = {0};
    summary.frames = frames;
    if (frames == 0) {
        return summary;
    }
    // Late handlers may still write after the deadline. The process exits
    // right after the probe, so these slots are intentionally not freed.
    double *times = calloc(frames, sizeof(double));
    uint8_t *states = calloc(frames, sizeof(uint8_t));
    if (times == NULL || states == NULL) {
        return summary;
    }
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app finishLaunching];
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (device == nil) {
            return summary;
        }
        summary.device = 1;
        id<MTLCommandQueue> queue = [device newCommandQueue];
        const NSRect frame = NSMakeRect(160, 160, 320, 240);
        NSWindow *window = [[NSWindow alloc] initWithContentRect:frame
                                                       styleMask:NSWindowStyleMaskTitled
                                                         backing:NSBackingStoreBuffered
                                                           defer:NO];
        window.releasedWhenClosed = NO;
        window.title = @"GitDoc display probe";
        GitDocProbeView *view = [[GitDocProbeView alloc] initWithFrame:frame];
        view.wantsLayer = YES;
        window.contentView = view;
        CAMetalLayer *layer = (CAMetalLayer *)view.layer;
        if (![layer isKindOfClass:[CAMetalLayer class]]) {
            [window close];
            return summary;
        }
        const CGFloat scale = window.backingScaleFactor;
        layer.device = device;
        layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        layer.contentsScale = scale;
        layer.drawableSize = CGSizeMake(frame.size.width * scale, frame.size.height * scale);
        [window makeKeyAndOrderFront:nil];
        [app activateIgnoringOtherApps:YES];
        gitdoc_probe_pump(app, 0.5);

        for (uint32_t index = 0; index < frames; index++) {
            gitdoc_probe_pump(app, 1.0 / 60.0);
            id<CAMetalDrawable> drawable = [layer nextDrawable];
            if (drawable == nil) {
                summary.unavailable++;
                continue;
            }
            MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
            pass.colorAttachments[0].texture = drawable.texture;
            pass.colorAttachments[0].loadAction = MTLLoadActionClear;
            pass.colorAttachments[0].storeAction = MTLStoreActionStore;
            const double shade = (double)(index % 2);
            pass.colorAttachments[0].clearColor = MTLClearColorMake(shade, 0.4, 1.0 - shade, 1.0);
            id<MTLCommandBuffer> render = [queue commandBuffer];
            [[render renderCommandEncoderWithDescriptor:pass] endEncoding];
            [render commit];
            double *slot = &times[index];
            uint8_t *state = &states[index];
            [drawable addPresentedHandler:^(id<MTLDrawable> presented) {
                *slot = presented.presentedTime;
                __atomic_store_n(state, 1, __ATOMIC_RELEASE);
            }];
            // Mirrors wgpu: a separate command buffer presents the rendered drawable.
            id<MTLCommandBuffer> present = [queue commandBuffer];
            [present presentDrawable:drawable];
            [present commit];
        }

        // The deadline only bounds collection; missing handlers stay missing.
        for (int wait = 0; wait < 120; wait++) {
            uint32_t arrived = 0;
            for (uint32_t index = 0; index < frames; index++) {
                arrived += __atomic_load_n(&states[index], __ATOMIC_ACQUIRE);
            }
            if (arrived + summary.unavailable >= frames) {
                break;
            }
            gitdoc_probe_pump(app, 1.0 / 60.0);
        }
        summary.visible = (window.occlusionState & NSWindowOcclusionStateVisible) != 0;
        double last = 0.0;
        summary.ordered = 1;
        for (uint32_t index = 0; index < frames; index++) {
            if (__atomic_load_n(&states[index], __ATOMIC_ACQUIRE) == 0) {
                continue;
            }
            summary.callbacks++;
            const double presented = times[index];
            if (!isfinite(presented) || presented < 0.0) {
                summary.invalid++;
            } else if (presented == 0.0) {
                summary.zero++;
            } else {
                summary.positive++;
                if (presented <= last) {
                    summary.ordered = 0;
                }
                last = presented;
            }
        }
        if (summary.positive == 0) {
            summary.ordered = 0;
        }
        [window close];
    }
    return summary;
}
