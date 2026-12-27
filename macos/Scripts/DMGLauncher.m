// 访达入口。只运行随包启动脚本，使用私有目录初始化，不请求管理员权限。
#import <AppKit/AppKit.h>

@interface Launcher : NSObject <NSApplicationDelegate> {
    NSTask *task;
    NSWindow *panel;
    NSTextField *detail;
    NSTimeInterval started;
    NSInteger elapsed;
    BOOL shown;
    BOOL reopenRequested;
}
- (void)start;
@end

@implementation Launcher
- (NSRunningApplication *)manager {
    return [[NSRunningApplication runningApplicationsWithBundleIdentifier:@"local.autosali.manager"] firstObject];
}

- (NSString *)logPath {
    return [NSHomeDirectory() stringByAppendingPathComponent:
        @"Library/Application Support/AutoSali/launch.log"];
}

- (void)revealLog:(id)sender {
    [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:@[[NSURL fileURLWithPath:[self logPath]]]];
}

- (NSString *)phase {
    // 仅显示本机已知的启动阶段，绝不把构建工具或远端的原始诊断投到面板上。
    NSString *initial = @"核对安装文件";
    NSFileHandle *file = [NSFileHandle fileHandleForReadingAtPath:[self logPath]];
    if (!file) return initial;
    @try {
        unsigned long long size = [file seekToEndOfFile];
        [file seekToFileOffset:size > 16384 ? size - 16384 : 0];
        NSData *data = [file readDataOfLength:16384];
        if (size > 16384) {
            NSRange first = [data rangeOfData:[@"\n" dataUsingEncoding:NSUTF8StringEncoding]
                options:0 range:NSMakeRange(0, [data length])];
            if (first.location != NSNotFound) data = [data subdataWithRange:
                NSMakeRange(NSMaxRange(first), [data length] - NSMaxRange(first))];
        }
        NSString *text = [[[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] autorelease];
        NSArray *phases = @[@"切换已核验版本", @"核对本机组件缓存", @"下载工具", @"工具摘要已核对",
            @"离线同步锁定依赖", @"联网补齐缺少的依赖", @"已核实本版运行环境", @"构建和签名 Mac 界面",
            @"核对数据库和备份", @"等待本机管理服务就绪", @"打开管理窗口", @"管理窗口已显示"];
        for (NSString *line in [[text componentsSeparatedByString:@"\n"] reverseObjectEnumerator]) {
            NSScanner *scanner = [NSScanner scannerWithString:line];
            NSInteger received;
            if ([scanner scanString:@"启动阶段：下载工具（已收 " intoString:NULL] &&
                [scanner scanInteger:&received] && received > 0 && received < 65536 &&
                [scanner scanString:@"KiB，" intoString:NULL])
                return [NSString stringWithFormat:@"继续下载工具 · 已收 %ld KiB", (long)received];
            for (NSString *phase in phases)
                if ([line hasPrefix:[@"启动阶段：" stringByAppendingString:phase]]) return phase;
        }
    } @catch (NSException *error) {
        return initial;
    } @finally {
        [file closeFile];
    }
    return initial;
}

- (void)failure:(int)status {
    [panel orderOut:nil];
    NSString *message = @"请检查网络、可用空间及命令行开发工具。若旧版仍在运行，请先停止旧版后台。";
    if (status == 10) message = @"请先将 AutoSali 拖入“应用程序”，再从那里打开。";
    if (status == 11) message = @"首次启动需要 Apple 命令行开发工具。请完成系统提示的安装，再打开 AutoSali。";
    if (status == 13) message = @"安装文件校验失败，已停止启动。请保留数据，重新取得完整安装包。";
    if (status == 14) message = @"工具下载未完成，请检查网络后重新打开。已核实的组件可继续使用。";
    if (status == 15) message = @"锁定依赖未就绪，请核对网络、磁盘空间和启动记录，再重新打开。";
    NSAlert *alert = [[NSAlert alloc] init];
    [alert setMessageText:@"AutoSali 未能启动"];
    [alert setInformativeText:message];
    [alert addButtonWithTitle:@"关闭"];
    NSString *log = [self logPath];
    if (status != 10 && [[NSFileManager defaultManager] fileExistsAtPath:log])
        [alert addButtonWithTitle:@"查看启动记录"];
    [[NSApplication sharedApplication] activateIgnoringOtherApps:YES];
    if ([alert runModal] == NSAlertSecondButtonReturn)
        [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:@[[NSURL fileURLWithPath:log]]];
    [[NSApplication sharedApplication] terminate:nil];
}

- (void)tick:(NSTimer *)timer {
    NSInteger seconds = (NSInteger)([[NSProcessInfo processInfo] systemUptime] - started);
    if (!shown && elapsed != seconds) {
        elapsed = seconds;
        [detail setStringValue:[NSString stringWithFormat:@"%@ · 已用 %ld 秒", [self phase], (long)elapsed]];
    }
    if (!shown && [self manager] && [[self phase] isEqualToString:@"管理窗口已显示"]) {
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
        [detail setStringValue:@"等待上一次后台退出…"];
        [panel makeKeyAndOrderFront:nil];
    }
    return NO;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self start];
}

- (void)start {
    shown = NO;
    started = [[NSProcessInfo processInfo] systemUptime];
    elapsed = 0;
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
    detail = [NSTextField labelWithString:@"核对安装文件…"];
    [detail setFrame:NSMakeRect(106, 62, 320, 22)];
    [content addSubview:detail];
    NSButton *record = [NSButton buttonWithTitle:@"查看启动记录" target:self action:@selector(revealLog:)];
    [record setFrame:NSMakeRect(290, 12, 126, 32)];
    [content addSubview:record];
    NSProgressIndicator *bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(26, 22, 252, 15)];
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
