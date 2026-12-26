// 访达入口。只运行随包启动脚本，使用私有目录初始化，不请求管理员权限。
#import <AppKit/AppKit.h>

@interface Launcher : NSObject <NSApplicationDelegate> {
    NSTask *task;
    NSWindow *panel;
    BOOL shown;
    BOOL reopenRequested;
}
- (void)start;
@end

@implementation Launcher
- (NSRunningApplication *)manager {
    return [[NSRunningApplication runningApplicationsWithBundleIdentifier:@"local.autosali.manager"] firstObject];
}

- (void)failure:(int)status {
    [panel orderOut:nil];
    NSString *message = @"请检查网络、可用空间及命令行开发工具。若旧版仍在运行，请先停止旧版后台。";
    if (status == 10) message = @"请先将 AutoSali 拖入“应用程序”，再从那里打开。";
    if (status == 11) message = @"首次启动需要 Apple 命令行开发工具。请完成系统提示的安装，再打开 AutoSali。";
    if (status == 13) message = @"安装文件校验失败，已停止启动。请保留数据，重新取得完整安装包。";
    NSAlert *alert = [[NSAlert alloc] init];
    [alert setMessageText:@"AutoSali 未能启动"];
    [alert setInformativeText:message];
    [alert addButtonWithTitle:@"关闭"];
    NSString *log = [NSHomeDirectory() stringByAppendingPathComponent:
        @"Library/Application Support/AutoSali/launch.log"];
    if (status != 10 && [[NSFileManager defaultManager] fileExistsAtPath:log])
        [alert addButtonWithTitle:@"查看启动记录"];
    [[NSApplication sharedApplication] activateIgnoringOtherApps:YES];
    if ([alert runModal] == NSAlertSecondButtonReturn)
        [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:@[[NSURL fileURLWithPath:log]]];
    [[NSApplication sharedApplication] terminate:nil];
}

- (void)tick:(NSTimer *)timer {
    if (!shown && [self manager]) {
        shown = YES;
        [panel orderOut:nil];
        [[self manager] activateWithOptions:NSApplicationActivateIgnoringOtherApps];
    }
    if (![task isRunning]) {
        [timer invalidate];
        int status = [task terminationStatus];
        if (status != 0) [self failure:status];
        else if (reopenRequested) [self start];
        else [[NSApplication sharedApplication] terminate:nil];
    }
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
    NSRunningApplication *running = [self manager];
    if (running) [running activateWithOptions:NSApplicationActivateIgnoringOtherApps];
    else if (!shown) [panel makeKeyAndOrderFront:nil];
    else {
        // 上次退出还在等待后台和数据库释放，保留这一次重新打开请求。
        reopenRequested = YES;
        [panel makeKeyAndOrderFront:nil];
    }
    return NO;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self start];
}

- (void)start {
    shown = NO;
    reopenRequested = NO;
    NSApplication *app = [NSApplication sharedApplication];
    NSRunningApplication *running = [self manager];
    if (running) {
        [running activateWithOptions:NSApplicationActivateIgnoringOtherApps];
        [app terminate:nil];
        return;
    }
    NSBundle *bundle = [NSBundle mainBundle];
    if (panel) [panel close];
    panel = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 430, 146)
        styleMask:NSWindowStyleMaskTitled backing:NSBackingStoreBuffered defer:NO];
    [panel setTitle:@"AutoSali"];
    [panel center];
    NSView *content = [panel contentView];
    NSImageView *icon = [[NSImageView alloc] initWithFrame:NSMakeRect(20, 53, 72, 72)];
    [icon setImage:[app applicationIconImage]];
    [content addSubview:icon];
    NSTextField *title = [NSTextField labelWithString:@"正在启动 AutoSali"];
    [title setFont:[NSFont boldSystemFontOfSize:17]];
    [title setFrame:NSMakeRect(106, 92, 300, 24)];
    [content addSubview:title];
    NSTextField *detail = [NSTextField labelWithString:@"首次启动需联网准备组件，可能需要几分钟。"];
    [detail setFrame:NSMakeRect(106, 62, 320, 22)];
    [content addSubview:detail];
    NSProgressIndicator *bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(26, 24, 378, 15)];
    [bar setIndeterminate:YES];
    [content addSubview:bar];
    [bar startAnimation:nil];
    [panel makeKeyAndOrderFront:nil];
    [app activateIgnoringOtherApps:YES];
    [task release];
    task = [[NSTask alloc] init];
    [task setExecutableURL:[NSURL fileURLWithPath:@"/bin/bash"]];
    [task setArguments:@[
        [[bundle resourcePath] stringByAppendingPathComponent:@"desktop.sh"],
        [bundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"],
        [bundle objectForInfoDictionaryKey:@"AutoSaliPackageSHA256"],
        [bundle objectForInfoDictionaryKey:@"AutoSaliManifestSHA256"]
    ]];
    [task setStandardInput:[NSFileHandle fileHandleWithNullDevice]];
    [task setStandardOutput:[NSFileHandle fileHandleWithNullDevice]];
    [task setStandardError:[NSFileHandle fileHandleWithNullDevice]];
    if (![task launchAndReturnError:NULL]) {
        [self failure:1];
        return;
    }
    [NSTimer scheduledTimerWithTimeInterval:0.4 target:self selector:@selector(tick:)
        userInfo:nil repeats:YES];
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        Launcher *launcher = [[Launcher alloc] init];
        [app setDelegate:launcher];
        [app run];
    }
    return 0;
}
