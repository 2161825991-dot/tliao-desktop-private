#import <Cocoa/Cocoa.h>
#import <CommonCrypto/CommonDigest.h>
#import <Security/Security.h>
#import <WebKit/WebKit.h>
#import <libproc.h>
#import <signal.h>
#import <unistd.h>

static NSString * const HubURLString = @"http://127.0.0.1:8765/";
static NSString * const HubStatusURLString = @"http://127.0.0.1:8765/healthz";
static NSString * const HubBootstrapURLString = @"http://127.0.0.1:8765/api/session/bootstrap";
static NSString * const AdminTokenService = @"local.agenthub.admin-token";
static NSString * const DeviceSecretService = @"local.agenthub.device-secret";
static NSString * const BackupSecretService = @"local.agenthub.backup-secret";
static NSString * const LegacySecretStoreSHA256 = @"1061ef11d97ecea0be921087e1f373fae1026ad0fdc53871a8203170ab6fff62";
static volatile sig_atomic_t OwnedHubProcessGroup = 0;

static void TerminationSignalHandler(int signalValue) {
    pid_t processGroup = (pid_t)OwnedHubProcessGroup;
    if (processGroup > 0) kill(-processGroup, SIGTERM);
    _exit(128 + signalValue);
}

static NSString *HTMLEscape(NSString *value) {
    NSString *result = value ?: @"";
    result = [result stringByReplacingOccurrencesOfString:@"&" withString:@"&amp;"];
    result = [result stringByReplacingOccurrencesOfString:@"<" withString:@"&lt;"];
    result = [result stringByReplacingOccurrencesOfString:@">" withString:@"&gt;"];
    return result;
}

static NSString *SHA256Hex(NSData *data) {
    if (data.length == 0) return @"";
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    NSMutableString *result = [NSMutableString stringWithCapacity:CC_SHA256_DIGEST_LENGTH * 2];
    for (NSUInteger index = 0; index < CC_SHA256_DIGEST_LENGTH; index++) {
        [result appendFormat:@"%02x", digest[index]];
    }
    return result;
}

@interface AppDelegate : NSObject <NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate>
@property (strong) NSWindow *window;
@property (strong) WKWebView *webView;
@property (strong) NSStatusItem *statusItem;
@property (strong) NSTask *hubTask;
@property (copy) NSString *appSupportPath;
@property (copy) NSString *logsPath;
@property (copy) NSString *serverPath;
@property (copy) NSString *bundledSecretStorePath;
@property (copy) NSString *secretStorePath;
@property BOOL ownsHub;
@property BOOL terminating;
@property NSInteger healthAttempts;
@property pid_t ownedHubProcessGroup;
@end

@implementation AppDelegate

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self configurePaths];
    [self configureMainMenu];
    [self buildWindow];
    [self configureStatusItem];
    [self showStateWithTitle:@"t聊正在启动" message:@"正在准备本地数据和服务。" logs:NO];

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSError *error = nil;
        BOOL prepared = [self prepareDataAndMigration:&error];
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!prepared) {
                [self showStateWithTitle:@"数据迁移失败"
                                 message:error.localizedDescription ?: @"原数据没有被修改，请查看日志后重试。"
                                    logs:YES];
                return;
            }
            [self startOrConnect];
        });
    });
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    return NO;
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)flag {
    if (!flag) [self showMainWindow:nil];
    return YES;
}

- (BOOL)applicationSupportsSecureRestorableState:(NSApplication *)app {
    return YES;
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    self.terminating = YES;
    if (self.ownsHub && self.ownedHubProcessGroup > 0) {
        pid_t processGroup = self.ownedHubProcessGroup;
        OwnedHubProcessGroup = 0;
        kill(-processGroup, SIGTERM);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.0 * NSEC_PER_SEC)),
                       dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            if (kill(-processGroup, 0) == 0) kill(-processGroup, SIGKILL);
        });
    }
}

- (void)configurePaths {
    NSString *home = NSHomeDirectory();
    self.appSupportPath = [home stringByAppendingPathComponent:@"Library/Application Support/Agent Hub"];
    self.logsPath = [home stringByAppendingPathComponent:@"Library/Logs/Agent Hub"];
    self.serverPath = [[NSBundle mainBundle] pathForResource:@"AgentHubServer" ofType:nil];
    self.bundledSecretStorePath = [[NSBundle mainBundle] pathForResource:@"AgentHubSecretStore" ofType:nil];
    self.secretStorePath = [self.appSupportPath stringByAppendingPathComponent:@"AgentHubSecretStore"];
}

- (void)configureMainMenu {
    NSMenu *mainMenu = [[NSMenu alloc] initWithTitle:@""];

    NSMenuItem *applicationMenuItem = [[NSMenuItem alloc] initWithTitle:@"t聊" action:nil keyEquivalent:@""];
    NSMenu *applicationMenu = [[NSMenu alloc] initWithTitle:@"t聊"];
    [applicationMenu addItemWithTitle:@"关于 t聊" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [applicationMenu addItem:NSMenuItem.separatorItem];
    NSMenuItem *showItem = [applicationMenu addItemWithTitle:@"显示 t聊" action:@selector(showMainWindow:) keyEquivalent:@"0"];
    showItem.target = self;
    [applicationMenu addItemWithTitle:@"隐藏 t聊" action:@selector(hide:) keyEquivalent:@"h"];
    [applicationMenu addItemWithTitle:@"隐藏其他" action:@selector(hideOtherApplications:) keyEquivalent:@"h"].keyEquivalentModifierMask = NSEventModifierFlagOption | NSEventModifierFlagCommand;
    [applicationMenu addItemWithTitle:@"全部显示" action:@selector(unhideAllApplications:) keyEquivalent:@""];
    [applicationMenu addItem:NSMenuItem.separatorItem];
    NSMenuItem *quitItem = [applicationMenu addItemWithTitle:@"退出 t聊" action:@selector(quitApplication:) keyEquivalent:@"q"];
    quitItem.target = self;
    applicationMenuItem.submenu = applicationMenu;
    [mainMenu addItem:applicationMenuItem];

    NSMenuItem *editMenuItem = [[NSMenuItem alloc] initWithTitle:@"编辑" action:nil keyEquivalent:@""];
    NSMenu *editMenu = [[NSMenu alloc] initWithTitle:@"编辑"];
    [editMenu addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];
    [editMenu addItemWithTitle:@"重做" action:@selector(redo:) keyEquivalent:@"Z"];
    [editMenu addItem:NSMenuItem.separatorItem];
    [editMenu addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [editMenu addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];
    [editMenu addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [editMenu addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    editMenuItem.submenu = editMenu;
    [mainMenu addItem:editMenuItem];

    NSApp.mainMenu = mainMenu;
}

- (void)buildWindow {
    NSRect frame = NSMakeRect(0, 0, 1180, 820);
    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                                         NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable)
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.title = @"t聊";
    self.window.minSize = NSMakeSize(900, 600);
    [self.window center];

    WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
    configuration.defaultWebpagePreferences.allowsContentJavaScript = YES;
    self.webView = [[WKWebView alloc] initWithFrame:frame configuration:configuration];
    self.webView.navigationDelegate = self;
    self.webView.UIDelegate = self;
    self.webView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.window.contentView = self.webView;
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)configureStatusItem {
    self.statusItem = [NSStatusBar.systemStatusBar statusItemWithLength:NSSquareStatusItemLength];
    NSStatusBarButton *button = self.statusItem.button;
    button.image = [NSImage imageWithSystemSymbolName:@"bubble.left.and.bubble.right.fill"
                            accessibilityDescription:@"t聊"];
    button.image.template = YES;
    button.toolTip = @"t聊正在后台运行";

    NSMenu *menu = [[NSMenu alloc] initWithTitle:@"t聊"];
    NSMenuItem *showItem = [[NSMenuItem alloc] initWithTitle:@"打开 t聊"
                                                     action:@selector(showMainWindow:)
                                              keyEquivalent:@""];
    showItem.target = self;
    [menu addItem:showItem];
    [menu addItem:NSMenuItem.separatorItem];
    NSMenuItem *quitItem = [[NSMenuItem alloc] initWithTitle:@"退出 t聊"
                                                     action:@selector(quitApplication:)
                                              keyEquivalent:@"q"];
    quitItem.target = self;
    [menu addItem:quitItem];
    self.statusItem.menu = menu;
}

- (void)showMainWindow:(id)sender {
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)quitApplication:(id)sender {
    [NSApp terminate:nil];
}

- (BOOL)prepareDataAndMigration:(NSError **)error {
    NSFileManager *manager = NSFileManager.defaultManager;
    NSDictionary *privateDirectory = @{NSFilePosixPermissions: @0700};
    if (![manager createDirectoryAtPath:self.appSupportPath withIntermediateDirectories:YES attributes:privateDirectory error:error]) {
        return NO;
    }
    if (![manager createDirectoryAtPath:self.logsPath withIntermediateDirectories:YES attributes:privateDirectory error:error]) {
        return NO;
    }
    [manager setAttributes:privateDirectory ofItemAtPath:self.appSupportPath error:nil];
    [manager setAttributes:privateDirectory ofItemAtPath:self.logsPath error:nil];
    [self secureFilesInDirectory:self.appSupportPath];
    [self pruneAndSecureLogs];
    if (![self ensureSecretStore:error]) return NO;
    NSString *database = [self.appSupportPath stringByAppendingPathComponent:@"agent_hub.db"];
    if ([manager fileExistsAtPath:database]) return [self migrateSecretsToKeychain:error];

    NSString *legacy = [self findLegacyDataDirectory];
    if (!legacy) return [self migrateSecretsToKeychain:error];
    if (![self importLegacySecretsFromDirectory:legacy error:error]) return NO;
    if (!self.serverPath || ![manager isExecutableFileAtPath:self.serverPath]) {
        if (error) {
            *error = [NSError errorWithDomain:@"AgentHub" code:10
                                     userInfo:@{NSLocalizedDescriptionKey: @"App 内缺少 AgentHubServer。"}];
        }
        return NO;
    }

    NSString *migrationLog = [self.logsPath stringByAppendingPathComponent:@"migration.log"];
    [manager createFileAtPath:migrationLog contents:nil attributes:@{NSFilePosixPermissions: @0600}];
    [manager setAttributes:@{NSFilePosixPermissions: @0600} ofItemAtPath:migrationLog error:nil];
    NSFileHandle *logHandle = [NSFileHandle fileHandleForWritingAtPath:migrationLog];
    [logHandle seekToEndOfFile];
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:self.serverPath];
    task.arguments = @[@"--migrate-from", legacy, @"--migrate-only"];
    task.environment = [self serverEnvironment];
    task.standardOutput = logHandle;
    task.standardError = logHandle;
    @try {
        [task launchAndReturnError:error];
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:90.0];
        while (task.running && [deadline timeIntervalSinceNow] > 0) {
            [NSThread sleepForTimeInterval:0.1];
        }
        if (task.running) {
            pid_t pid = task.processIdentifier;
            [task terminate];
            [NSThread sleepForTimeInterval:0.5];
            if (pid > 0 && kill(pid, 0) == 0) kill(pid, SIGKILL);
            if (error) {
                *error = [NSError errorWithDomain:@"AgentHub" code:13 userInfo:@{
                    NSLocalizedDescriptionKey: @"旧版数据导入等待超时。请重新打开 App，并在 macOS 提示中允许访问‘文稿’文件夹。"
                }];
            }
            [logHandle closeFile];
            return NO;
        }
    } @catch (NSException *exception) {
        if (error) {
            *error = [NSError errorWithDomain:@"AgentHub" code:11
                                     userInfo:@{NSLocalizedDescriptionKey: exception.reason ?: @"迁移进程无法启动。"}];
        }
        [logHandle closeFile];
        return NO;
    }
    [logHandle closeFile];
    if (task.terminationStatus != 0) {
        if (error) {
            *error = [NSError errorWithDomain:@"AgentHub" code:12 userInfo:@{
                NSLocalizedDescriptionKey: [NSString stringWithFormat:@"导入失败，原项目数据保持不变。日志：%@", migrationLog]
            }];
        }
        return NO;
    }
    return [manager fileExistsAtPath:database] && [self migrateSecretsToKeychain:error];
}

- (BOOL)ensureSecretStore:(NSError **)error {
    NSFileManager *manager = NSFileManager.defaultManager;
    if (!self.bundledSecretStorePath ||
        ![manager isExecutableFileAtPath:self.bundledSecretStorePath]) {
        if (error) {
            *error = [NSError errorWithDomain:@"AgentHub" code:18 userInfo:@{
                NSLocalizedDescriptionKey: @"App 内缺少稳定的 Keychain 密钥组件，请重新安装 t聊。"
            }];
        }
        return NO;
    }

    NSData *bundled = [NSData dataWithContentsOfFile:self.bundledSecretStorePath];
    if (bundled.length == 0) return NO;
    if ([manager fileExistsAtPath:self.secretStorePath]) {
        NSDictionary *attributes = [manager attributesOfItemAtPath:self.secretStorePath error:nil];
        BOOL regular = [attributes[NSFileType] isEqualToString:NSFileTypeRegular];
        BOOL owned = [attributes[NSFileOwnerAccountID] unsignedIntegerValue] == getuid();
        NSData *installed = [NSData dataWithContentsOfFile:self.secretStorePath];
        if (!regular || !owned) {
            if (error) {
                *error = [NSError errorWithDomain:@"AgentHub" code:19 userInfo:@{
                    NSLocalizedDescriptionKey:
                        @"本机 Keychain 密钥组件与 App 不一致。为避免凭据丢失，t聊已停止启动，请重新安装相同版本。"
                }];
            }
            return NO;
        }
        if (![installed isEqualToData:bundled]) {
            // Only the exact helper shipped by the legacy Agent Hub build may be upgraded.
            if (![[SHA256Hex(installed) lowercaseString] isEqualToString:LegacySecretStoreSHA256]) {
                if (error) {
                    *error = [NSError errorWithDomain:@"AgentHub" code:19 userInfo:@{
                        NSLocalizedDescriptionKey:
                            @"本机 Keychain 密钥组件与 App 不一致。为避免凭据丢失，t聊已停止启动，请重新安装相同版本。"
                    }];
                }
                return NO;
            }
            NSString *temporary = [self.secretStorePath stringByAppendingString:@".new"];
            NSString *previous = [self.secretStorePath stringByAppendingString:@".legacy"];
            [manager removeItemAtPath:temporary error:nil];
            [manager removeItemAtPath:previous error:nil];
            if (![manager copyItemAtPath:self.bundledSecretStorePath toPath:temporary error:error]) return NO;
            [manager setAttributes:@{NSFilePosixPermissions: @0700} ofItemAtPath:temporary error:nil];
            if (![manager moveItemAtPath:self.secretStorePath toPath:previous error:error]) {
                [manager removeItemAtPath:temporary error:nil];
                return NO;
            }
            if (![manager moveItemAtPath:temporary toPath:self.secretStorePath error:error]) {
                [manager moveItemAtPath:previous toPath:self.secretStorePath error:nil];
                [manager removeItemAtPath:temporary error:nil];
                return NO;
            }
            [manager removeItemAtPath:previous error:nil];
            installed = [NSData dataWithContentsOfFile:self.secretStorePath];
            if (![installed isEqualToData:bundled]) return NO;
        }
        [manager setAttributes:@{NSFilePosixPermissions: @0700}
                  ofItemAtPath:self.secretStorePath
                         error:nil];
        return [manager isExecutableFileAtPath:self.secretStorePath];
    }

    NSString *temporary = [self.secretStorePath stringByAppendingString:@".new"];
    [manager removeItemAtPath:temporary error:nil];
    if (![manager copyItemAtPath:self.bundledSecretStorePath toPath:temporary error:error]) {
        return NO;
    }
    [manager setAttributes:@{NSFilePosixPermissions: @0700} ofItemAtPath:temporary error:nil];
    if (![manager moveItemAtPath:temporary toPath:self.secretStorePath error:error]) {
        [manager removeItemAtPath:temporary error:nil];
        return NO;
    }
    return [manager isExecutableFileAtPath:self.secretStorePath];
}

- (NSData *)runSecretStoreCommand:(NSString *)command
                          service:(NSString *)service
                            input:(NSData *)input
                           status:(int *)exitStatus {
    if (exitStatus) *exitStatus = -1;
    if (![NSFileManager.defaultManager isExecutableFileAtPath:self.secretStorePath]) return nil;

    NSTask *task = [[NSTask alloc] init];
    NSPipe *standardInput = [NSPipe pipe];
    NSPipe *standardOutput = [NSPipe pipe];
    task.executableURL = [NSURL fileURLWithPath:self.secretStorePath];
    task.arguments = @[command, service];
    task.standardInput = standardInput;
    task.standardOutput = standardOutput;
    task.standardError = NSFileHandle.fileHandleWithNullDevice;

    NSError *launchError = nil;
    @try {
        if (![task launchAndReturnError:&launchError]) return nil;
        if (input.length > 0) [standardInput.fileHandleForWriting writeData:input];
        [standardInput.fileHandleForWriting closeFile];

        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:5.0];
        while (task.running && [deadline timeIntervalSinceNow] > 0) {
            [NSThread sleepForTimeInterval:0.02];
        }
        if (task.running) {
            pid_t pid = task.processIdentifier;
            [task terminate];
            [NSThread sleepForTimeInterval:0.1];
            if (pid > 0 && kill(pid, 0) == 0) kill(pid, SIGKILL);
            return nil;
        }
    } @catch (NSException *exception) {
        return nil;
    }

    if (exitStatus) *exitStatus = task.terminationStatus;
    NSData *result = [standardOutput.fileHandleForReading readDataToEndOfFile];
    return result.length > 0 ? result : [NSData data];
}

- (NSString *)keychainSecretForService:(NSString *)service {
    int status = -1;
    NSData *data = [self runSecretStoreCommand:@"read"
                                       service:service
                                         input:nil
                                        status:&status];
    if (status != 0 || data.length == 0 || data.length > 4096) return nil;
    return [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
}

- (BOOL)storeKeychainSecret:(NSString *)secret service:(NSString *)service {
    if (secret.length == 0) return NO;
    NSData *data = [secret dataUsingEncoding:NSUTF8StringEncoding];
    int status = -1;
    [self runSecretStoreCommand:@"write"
                        service:service
                          input:data
                         status:&status];
    return status == 0;
}

- (NSString *)newRandomSecretWithBytes:(NSUInteger)length {
    NSMutableData *data = [NSMutableData dataWithLength:length];
    if (SecRandomCopyBytes(kSecRandomDefault, length, data.mutableBytes) != errSecSuccess) return nil;
    NSString *value = [data base64EncodedStringWithOptions:0];
    value = [value stringByReplacingOccurrencesOfString:@"+" withString:@"-"];
    value = [value stringByReplacingOccurrencesOfString:@"/" withString:@"_"];
    return [value stringByTrimmingCharactersInSet:
        [NSCharacterSet characterSetWithCharactersInString:@"="]];
}

- (NSString *)ensureKeychainSecretForService:(NSString *)service bytes:(NSUInteger)length {
    NSString *existing = [self keychainSecretForService:service];
    if (existing.length > 0) return existing;
    NSString *created = [self newRandomSecretWithBytes:length];
    return [self storeKeychainSecret:created service:service] ? created : nil;
}

- (BOOL)migrateSecretsToKeychain:(NSError **)error {
    NSArray<NSDictionary *> *items = @[
        @{
            @"path": [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_token"],
            @"service": AdminTokenService,
            @"bytes": @32
        },
        @{
            @"path": [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_device_secret"],
            @"service": DeviceSecretService,
            @"bytes": @48
        },
        @{
            @"path": [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_backup_secret"],
            @"service": BackupSecretService,
            @"bytes": @32
        }
    ];
    NSFileManager *manager = NSFileManager.defaultManager;
    for (NSDictionary *item in items) {
        NSString *path = item[@"path"];
        NSString *service = item[@"service"];
        NSString *secret = nil;
        if ([manager fileExistsAtPath:path]) {
            secret = [[NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:nil]
                      stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            if (secret.length > 0 && ![self storeKeychainSecret:secret service:service]) {
                if (error) {
                    *error = [NSError errorWithDomain:@"AgentHub" code:21 userInfo:@{
                        NSLocalizedDescriptionKey: @"无法把本机凭据写入 macOS Keychain，原凭据文件保持不变。"
                    }];
                }
                return NO;
            }
            if (secret.length > 0) [manager removeItemAtPath:path error:nil];
        }
        if (secret.length == 0 &&
            ![self ensureKeychainSecretForService:service bytes:[item[@"bytes"] unsignedIntegerValue]]) {
            if (error) {
                *error = [NSError errorWithDomain:@"AgentHub" code:22 userInfo:@{
                    NSLocalizedDescriptionKey: @"无法在 macOS Keychain 中创建 t聊凭据。"
                }];
            }
            return NO;
        }
    }
    return YES;
}

- (BOOL)importLegacySecretsFromDirectory:(NSString *)directory error:(NSError **)error {
    NSArray<NSDictionary *> *items = @[
        @{@"name": @".agent_hub_token", @"service": AdminTokenService},
        @{@"name": @".agent_hub_device_secret", @"service": DeviceSecretService}
    ];
    NSFileManager *manager = NSFileManager.defaultManager;
    for (NSDictionary *item in items) {
        NSString *path = [directory stringByAppendingPathComponent:item[@"name"]];
        if (![manager fileExistsAtPath:path]) continue;
        NSDictionary *attributes = [manager attributesOfItemAtPath:path error:nil];
        if (![attributes[NSFileType] isEqualToString:NSFileTypeRegular] ||
            [attributes fileSize] == 0 || [attributes fileSize] > 4096) {
            if (error) {
                *error = [NSError errorWithDomain:@"AgentHub" code:23 userInfo:@{
                    NSLocalizedDescriptionKey: @"旧版 Agent Hub / t聊凭据文件格式异常，迁移已停止且原数据保持不变。"
                }];
            }
            return NO;
        }
        NSString *secret = [[NSString stringWithContentsOfFile:path
                                                     encoding:NSUTF8StringEncoding
                                                        error:nil]
                            stringByTrimmingCharactersInSet:
                                NSCharacterSet.whitespaceAndNewlineCharacterSet];
        if (secret.length == 0 || secret.length > 4096 ||
            ![self storeKeychainSecret:secret service:item[@"service"]]) {
            if (error) {
                *error = [NSError errorWithDomain:@"AgentHub" code:24 userInfo:@{
                    NSLocalizedDescriptionKey: @"无法把旧版 Agent Hub / t聊凭据安全迁入 macOS Keychain。"
                }];
            }
            return NO;
        }
    }
    return YES;
}

- (NSString *)findLegacyDataDirectory {
    NSFileManager *manager = NSFileManager.defaultManager;
    NSString *home = NSHomeDirectory();
    NSArray<NSString *> *candidates = @[
        [home stringByAppendingPathComponent:@"Documents/Codex/2026-05-29/agent-open-claw-hermes/agent-hub-local"],
        [home stringByAppendingPathComponent:@"Documents/agent-open-claw-hermes/agent-hub-local"],
        [home stringByAppendingPathComponent:@"Documents/agent-hub-local"]
    ];
    for (NSString *candidate in candidates) {
        if ([manager fileExistsAtPath:[candidate stringByAppendingPathComponent:@"agent_hub.db"]]) return candidate;
    }

    NSURL *codexRoot = [NSURL fileURLWithPath:[home stringByAppendingPathComponent:@"Documents/Codex"] isDirectory:YES];
    NSDirectoryEnumerator<NSURL *> *enumerator = [manager enumeratorAtURL:codexRoot
                                               includingPropertiesForKeys:nil
                                                                  options:(NSDirectoryEnumerationSkipsHiddenFiles |
                                                                           NSDirectoryEnumerationSkipsPackageDescendants)
                                                             errorHandler:^BOOL(NSURL *url, NSError *enumerationError) {
        return YES;
    }];
    for (NSURL *url in enumerator) {
        if ([url.lastPathComponent isEqualToString:@"agent_hub.db"] &&
            [url.URLByDeletingLastPathComponent.lastPathComponent isEqualToString:@"agent-hub-local"]) {
            return url.URLByDeletingLastPathComponent.path;
        }
    }
    return nil;
}

- (NSMutableDictionary<NSString *, NSString *> *)serverEnvironment {
    NSMutableDictionary<NSString *, NSString *> *environment = [NSProcessInfo.processInfo.environment mutableCopy];
    environment[@"AGENT_HUB_DB_PATH"] = [self.appSupportPath stringByAppendingPathComponent:@"agent_hub.db"];
    environment[@"AGENT_HUB_TOKEN_PATH"] = [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_token"];
    environment[@"AGENT_HUB_DEVICE_SECRET_PATH"] = [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_device_secret"];
    environment[@"AGENT_HUB_BACKUP_SECRET_PATH"] = [self.appSupportPath stringByAppendingPathComponent:@".agent_hub_backup_secret"];
    environment[@"AGENT_HUB_TOKEN"] = [self ensureKeychainSecretForService:AdminTokenService bytes:32] ?: @"";
    environment[@"AGENT_HUB_DEVICE_SECRET"] = [self ensureKeychainSecretForService:DeviceSecretService bytes:48] ?: @"";
    environment[@"AGENT_HUB_BACKUP_SECRET"] = [self ensureKeychainSecretForService:BackupSecretService bytes:32] ?: @"";
    environment[@"AGENT_HUB_VERSION"] = @"2.0.0";
    // Bind the restricted Agent plane to the current RFC1918 interface when available.
    // The administration plane remains loopback-only in server.py.
    if (environment[@"AGENT_HUB_ALLOW_LAN"].length == 0) {
        environment[@"AGENT_HUB_ALLOW_LAN"] = @"1";
    }
    return environment;
}

- (void)startOrConnect {
    [self checkHub:^(BOOL healthy) {
        if (healthy) {
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
                pid_t bundledGroup = [self bundledHubProcessGroup];
                dispatch_async(dispatch_get_main_queue(), ^{
                    self.ownsHub = bundledGroup > 0;
                    self.ownedHubProcessGroup = bundledGroup;
                    OwnedHubProcessGroup = bundledGroup;
                    [self loadHub];
                });
            });
            return;
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            NSString *occupant = [self portOccupant];
            dispatch_async(dispatch_get_main_queue(), ^{
                if (occupant.length > 0) {
                    [self showStateWithTitle:@"端口 8765 已被占用"
                                     message:[NSString stringWithFormat:@"t聊没有占用该端口。当前监听进程：\n%@", occupant]
                                        logs:NO];
                    return;
                }
                [self launchBundledHub];
            });
        });
    }];
}

- (void)launchBundledHub {
    if (self.hubTask.running) {
        [self pollHubHealth];
        return;
    }
    if (!self.serverPath || ![NSFileManager.defaultManager isExecutableFileAtPath:self.serverPath]) {
        [self showStateWithTitle:@"App 文件不完整" message:@"找不到内置 AgentHubServer，请重新安装。" logs:YES];
        return;
    }
    NSString *stdoutPath = [self.logsPath stringByAppendingPathComponent:@"hub.log"];
    NSString *stderrPath = [self.logsPath stringByAppendingPathComponent:@"hub-error.log"];
    [self rotateLogAtPath:stdoutPath];
    [self rotateLogAtPath:stderrPath];
    NSDictionary *privateFile = @{NSFilePosixPermissions: @0600};
    [NSFileManager.defaultManager createFileAtPath:stdoutPath contents:nil attributes:privateFile];
    [NSFileManager.defaultManager createFileAtPath:stderrPath contents:nil attributes:privateFile];
    [NSFileManager.defaultManager setAttributes:privateFile ofItemAtPath:stdoutPath error:nil];
    [NSFileManager.defaultManager setAttributes:privateFile ofItemAtPath:stderrPath error:nil];
    NSFileHandle *stdoutHandle = [NSFileHandle fileHandleForWritingAtPath:stdoutPath];
    NSFileHandle *stderrHandle = [NSFileHandle fileHandleForWritingAtPath:stderrPath];
    [stdoutHandle seekToEndOfFile];
    [stderrHandle seekToEndOfFile];

    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:self.serverPath];
    task.arguments = @[
        @"--runtime", @"asgi",
        @"--host", @"127.0.0.1",
        @"--agent-host", @"auto",
        @"--port", @"8765"
    ];
    task.environment = [self serverEnvironment];
    task.standardOutput = stdoutHandle;
    task.standardError = stderrHandle;
    __weak typeof(self) weakSelf = self;
    task.terminationHandler = ^(NSTask *finished) {
        [stdoutHandle closeFile];
        [stderrHandle closeFile];
        dispatch_async(dispatch_get_main_queue(), ^{
            typeof(self) strongSelf = weakSelf;
            if (!strongSelf || strongSelf.terminating) return;
            [strongSelf showStateWithTitle:@"t聊服务已停止"
                                   message:[NSString stringWithFormat:@"退出代码 %d。数据没有丢失，可查看日志后重试。", finished.terminationStatus]
                                      logs:YES];
        });
    };
    NSError *error = nil;
    if (![task launchAndReturnError:&error]) {
        [self showStateWithTitle:@"t聊无法启动" message:error.localizedDescription logs:YES];
        return;
    }
    self.hubTask = task;
    self.ownsHub = YES;
    self.ownedHubProcessGroup = task.processIdentifier;
    OwnedHubProcessGroup = task.processIdentifier;
    self.healthAttempts = 0;
    [self pollHubHealth];
}

- (void)pollHubHealth {
    [self checkHub:^(BOOL healthy) {
        if (healthy) {
            [self loadHub];
            return;
        }
        self.healthAttempts += 1;
        if (!self.hubTask.running || self.healthAttempts >= 60) {
            [self showStateWithTitle:@"t聊启动超时"
                             message:@"服务没有在 15 秒内准备好。数据目录保持不变。"
                                logs:YES];
            return;
        }
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self pollHubHealth];
        });
    }];
}

- (void)checkHub:(void (^)(BOOL healthy))completion {
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:[NSURL URLWithString:HubStatusURLString]
                                                           cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                       timeoutInterval:1.0];
    [[[NSURLSession sharedSession] dataTaskWithRequest:request completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        BOOL healthy = NO;
        if (!error && data.length > 0) {
            NSDictionary *payload = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
            healthy = [payload[@"ok"] boolValue] && [payload[@"hub"] isEqualToString:@"agent-hub-local"];
        }
        dispatch_async(dispatch_get_main_queue(), ^{ completion(healthy); });
    }] resume];
}

- (NSString *)portOccupant {
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:@"/usr/sbin/lsof"];
    task.arguments = @[@"-nP", @"-iTCP:8765", @"-sTCP:LISTEN", @"-Fpc"];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [NSPipe pipe];
    NSError *error = nil;
    if (![task launchAndReturnError:&error]) return @"";
    [task waitUntilExit];
    NSData *data = [pipe.fileHandleForReading readDataToEndOfFile];
    NSString *raw = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    NSMutableArray<NSString *> *parts = [NSMutableArray array];
    for (NSString *line in [raw componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]) {
        if (line.length > 1 && ([line hasPrefix:@"p"] || [line hasPrefix:@"c"])) {
            [parts addObject:[line substringFromIndex:1]];
        }
    }
    return [parts componentsJoinedByString:@" / "];
}

- (pid_t)bundledHubProcessGroup {
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:@"/usr/sbin/lsof"];
    task.arguments = @[@"-nP", @"-t", @"-iTCP:8765", @"-sTCP:LISTEN"];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [NSPipe pipe];
    if (![task launchAndReturnError:nil]) return 0;
    [task waitUntilExit];
    NSString *raw = [[NSString alloc] initWithData:[pipe.fileHandleForReading readDataToEndOfFile]
                                          encoding:NSUTF8StringEncoding] ?: @"";
    pid_t pid = (pid_t)raw.intValue;
    if (pid <= 0) return 0;
    char pathBuffer[PROC_PIDPATHINFO_MAXSIZE] = {0};
    if (proc_pidpath(pid, pathBuffer, sizeof(pathBuffer)) <= 0) return 0;
    NSString *actualPath = [[[NSString alloc] initWithUTF8String:pathBuffer] stringByResolvingSymlinksInPath];
    NSString *expectedPath = [self.serverPath stringByResolvingSymlinksInPath];
    if (![actualPath isEqualToString:expectedPath]) return 0;
    pid_t processGroup = getpgid(pid);
    return processGroup > 0 ? processGroup : pid;
}

- (void)loadHub {
    NSString *token = [self keychainSecretForService:AdminTokenService];
    if (token.length == 0) {
        [self showStateWithTitle:@"管理会话无法建立"
                         message:@"本机管理凭据不存在。数据没有丢失，请查看日志后重试。"
                            logs:YES];
        return;
    }
    NSMutableURLRequest *bootstrap = [NSMutableURLRequest requestWithURL:[NSURL URLWithString:HubBootstrapURLString]
                                                             cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                         timeoutInterval:5.0];
    bootstrap.HTTPMethod = @"POST";
    bootstrap.HTTPBody = [@"{}" dataUsingEncoding:NSUTF8StringEncoding];
    [bootstrap setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    [bootstrap setValue:[@"Bearer " stringByAppendingString:token] forHTTPHeaderField:@"Authorization"];
    [[[NSURLSession sharedSession] dataTaskWithRequest:bootstrap completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        NSDictionary *payload = data.length > 0
            ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil]
            : nil;
        NSString *consumePath = [payload[@"consume_url"] isKindOfClass:NSString.class]
            ? payload[@"consume_url"]
            : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (error || consumePath.length == 0) {
                [self showStateWithTitle:@"管理会话无法建立"
                                 message:@"t聊拒绝了本机安全会话。请确认没有运行旧版服务后重试。"
                                    logs:YES];
                return;
            }
            NSURL *consumeURL = [NSURL URLWithString:consumePath relativeToURL:[NSURL URLWithString:HubURLString]];
            NSURLRequest *request = [NSURLRequest requestWithURL:consumeURL
                                                     cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                 timeoutInterval:8];
            [self.webView loadRequest:request];
        });
    }] resume];
}

- (void)rotateLogAtPath:(NSString *)path {
    NSFileManager *manager = NSFileManager.defaultManager;
    NSDictionary *attributes = [manager attributesOfItemAtPath:path error:nil];
    unsigned long long size = [attributes fileSize];
    if (size < 25ULL * 1024ULL * 1024ULL) return;
    NSString *previous = [path stringByAppendingString:@".1"];
    [manager removeItemAtPath:previous error:nil];
    [manager moveItemAtPath:path toPath:previous error:nil];
    [manager setAttributes:@{NSFilePosixPermissions: @0600} ofItemAtPath:previous error:nil];
}

- (void)secureFilesInDirectory:(NSString *)directory {
    NSFileManager *manager = NSFileManager.defaultManager;
    NSArray<NSString *> *files = [manager contentsOfDirectoryAtPath:directory error:nil] ?: @[];
    for (NSString *name in files) {
        if ([name isEqualToString:@"AgentHubSecretStore"]) continue;
        NSString *path = [directory stringByAppendingPathComponent:name];
        BOOL isDirectory = NO;
        if ([manager fileExistsAtPath:path isDirectory:&isDirectory] && !isDirectory) {
            [manager setAttributes:@{NSFilePosixPermissions: @0600} ofItemAtPath:path error:nil];
        }
    }
}

- (void)pruneAndSecureLogs {
    NSFileManager *manager = NSFileManager.defaultManager;
    NSDate *cutoff = [NSDate dateWithTimeIntervalSinceNow:-(14.0 * 24.0 * 60.0 * 60.0)];
    NSArray<NSString *> *files = [manager contentsOfDirectoryAtPath:self.logsPath error:nil] ?: @[];
    for (NSString *name in files) {
        NSString *path = [self.logsPath stringByAppendingPathComponent:name];
        NSDictionary *attributes = [manager attributesOfItemAtPath:path error:nil];
        if ([attributes[NSFileType] isEqualToString:NSFileTypeRegular]) {
            NSDate *modified = attributes[NSFileModificationDate];
            if (modified && [modified compare:cutoff] == NSOrderedAscending) {
                [manager removeItemAtPath:path error:nil];
            } else {
                [manager setAttributes:@{NSFilePosixPermissions: @0600} ofItemAtPath:path error:nil];
            }
        }
    }
}

- (void)showStateWithTitle:(NSString *)title message:(NSString *)message logs:(BOOL)showLogs {
    NSString *logButton = showLogs ? @"<button class='secondary' onclick=\"location.href='agenthub://open-logs'\">打开日志</button>" : @"";
    NSString *html = [NSString stringWithFormat:
        @"<!doctype html><html><head><meta charset='utf-8'><style>"
         "body{margin:0;display:grid;place-items:center;height:100vh;font:14px -apple-system,BlinkMacSystemFont,sans-serif;color:#202733;background:#f3f4f6}"
         "main{width:min(430px,calc(100vw - 48px));text-align:center}h1{font-size:21px;margin:0 0 10px;letter-spacing:0}"
         "p{color:#68717d;line-height:1.65;white-space:pre-line;margin:0 0 22px}button{height:38px;padding:0 18px;border:0;border-radius:8px;background:#07c160;color:white;font-weight:650;margin:0 4px}"
         "button.secondary{background:#fff;color:#313945;border:1px solid #d9dde3}</style></head><body><main><h1>%@</h1><p>%@</p>"
         "<button onclick=\"location.href='agenthub://retry'\">重试</button>%@</main></body></html>",
        HTMLEscape(title), HTMLEscape(message), logButton];
    [self.webView loadHTMLString:html baseURL:nil];
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationAction:(WKNavigationAction *)navigationAction
decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
    NSURL *url = navigationAction.request.URL;
    if ([url.scheme isEqualToString:@"agenthub"]) {
        decisionHandler(WKNavigationActionPolicyCancel);
        if ([url.host isEqualToString:@"retry"]) {
            [self showStateWithTitle:@"正在重试" message:@"正在检查本地服务。" logs:NO];
            [self startOrConnect];
        } else if ([url.host isEqualToString:@"open-logs"]) {
            [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:self.logsPath isDirectory:YES]];
        }
        return;
    }
    if (([url.scheme isEqualToString:@"http"] || [url.scheme isEqualToString:@"https"]) &&
        ![url.host isEqualToString:@"127.0.0.1"] &&
        ![url.host isEqualToString:@"localhost"]) {
        decisionHandler(WKNavigationActionPolicyCancel);
        [NSWorkspace.sharedWorkspace openURL:url];
        return;
    }
    decisionHandler(WKNavigationActionPolicyAllow);
}

- (void)webView:(WKWebView *)webView didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    if (!self.terminating) [self showStateWithTitle:@"连接中断" message:error.localizedDescription logs:YES];
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    if (!self.terminating) [self showStateWithTitle:@"连接中断" message:error.localizedDescription logs:YES];
}

- (void)webView:(WKWebView *)webView
runJavaScriptAlertPanelWithMessage:(NSString *)message
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(void))completionHandler {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = message.length > 0 ? message : @"提示";
    [alert addButtonWithTitle:@"确定"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(__unused NSModalResponse response) {
        completionHandler();
    }];
}

- (void)webView:(WKWebView *)webView
runJavaScriptConfirmPanelWithMessage:(NSString *)message
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(BOOL result))completionHandler {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = message.length > 0 ? message : @"请确认";
    [alert addButtonWithTitle:@"确定"];
    [alert addButtonWithTitle:@"取消"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        completionHandler(response == NSAlertFirstButtonReturn);
    }];
}

- (void)webView:(WKWebView *)webView
runJavaScriptTextInputPanelWithPrompt:(NSString *)prompt
defaultText:(NSString *)defaultText
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(NSString * _Nullable result))completionHandler {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = prompt.length > 0 ? prompt : @"请输入";
    NSTextField *input = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 320, 24)];
    input.stringValue = defaultText ?: @"";
    input.placeholderString = @"请输入名称";
    alert.accessoryView = input;
    [alert addButtonWithTitle:@"确定"];
    [alert addButtonWithTitle:@"取消"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        completionHandler(response == NSAlertFirstButtonReturn ? input.stringValue : nil);
    }];
}

- (void)webView:(WKWebView *)webView
runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(NSArray<NSURL *> * _Nullable))completionHandler {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseFiles = YES;
    panel.canChooseDirectories = NO;
    panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
    NSModalResponse response = [panel runModal];
    if (response == NSModalResponseOK) {
        completionHandler(panel.URLs);
    } else {
        completionHandler(nil);
    }
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        struct sigaction action = {0};
        action.sa_handler = TerminationSignalHandler;
        sigemptyset(&action.sa_mask);
        sigaction(SIGTERM, &action, NULL);
        sigaction(SIGINT, &action, NULL);
        sigaction(SIGHUP, &action, NULL);
        NSApplication *application = NSApplication.sharedApplication;
        AppDelegate *delegate = [[AppDelegate alloc] init];
        application.delegate = delegate;
        [application setActivationPolicy:NSApplicationActivationPolicyRegular];
        [application run];
    }
    return 0;
}
