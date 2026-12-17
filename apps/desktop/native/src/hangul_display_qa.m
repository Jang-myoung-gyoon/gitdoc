#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint64_t body;
    uint64_t cursor;
} GitDocPaintRevisions;

extern uint64_t gitdoc_hangul_display_surface(void);
extern uint64_t gitdoc_hangul_display_attempt(uint64_t surface, GitDocPaintRevisions *revisions);
extern void gitdoc_hangul_display_result(uint64_t surface, uint64_t frame,
                                         GitDocPaintRevisions revisions, bool from_callback,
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
            gitdoc_hangul_display_result(surface, frame, revisions, false, 0.0);
        } else {
            // Return the same drawable to wgpu for rendering and presentation.
            // The block owns only this attempt's immutable metadata.
            [drawable addPresentedHandler:^(id<MTLDrawable> presented) {
                gitdoc_hangul_display_result(surface, frame, revisions, true, presented.presentedTime);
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
