#import <AppKit/AppKit.h>

static NSString *const OpenTitle = @"Mở Firstmate";
static NSString *const QuitTitle = @"Thoát Firstmate";
static NSString *const QuitKey = @"q";
static NSString *const NoShortcut = @"";

typedef void (*FirstmateOpen)(void);

@interface FirstmateStatus : NSObject
@property(strong) NSStatusItem *item;
@property(assign) FirstmateOpen onOpen;
@end

@implementation FirstmateStatus
- (void)open:(id)sender {
    [NSApp unhide:nil];
    if (@available(macOS 14.0, *)) {
        [NSApp activate];
    } else {
        [NSApp activateIgnoringOtherApps:YES];
    }
    self.onOpen();
}

- (void)addOpen:(NSString *)title to:(NSMenu *)menu {
    NSMenuItem *entry = [menu addItemWithTitle:title action:@selector(open:) keyEquivalent:NoShortcut];
    entry.target = self;
}

- (void)update:(NSString *)title rows:(const char *const *)rows count:(size_t)count {
    self.item.button.title = title;
    self.item.button.toolTip = OpenTitle;
    NSMenu *menu = [NSMenu new];
    for (size_t index = 0; index < count; ++index) {
        [self addOpen:[NSString stringWithUTF8String:rows[index]] to:menu];
    }
    if (count) [menu addItem:NSMenuItem.separatorItem];
    [self addOpen:OpenTitle to:menu];
    [menu addItem:NSMenuItem.separatorItem];
    NSMenuItem *quit = [menu addItemWithTitle:QuitTitle action:@selector(terminate:) keyEquivalent:QuitKey];
    quit.target = NSApp;
    self.item.menu = menu;
}
@end

void firstmate_sync_status(const char *title, const char *const *rows, size_t count, FirstmateOpen onOpen) {
    static FirstmateStatus *status;
    if (!NSThread.isMainThread || !NSApp) return;
    if (!status) {
        status = [FirstmateStatus new];
        status.item = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
        status.onOpen = onOpen;
    }
    [status update:[NSString stringWithUTF8String:title] rows:rows count:count];
}
