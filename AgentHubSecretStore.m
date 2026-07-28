#import <Foundation/Foundation.h>
#import <Security/Security.h>
#import <libproc.h>
#import <unistd.h>

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"

static NSString * const SecretStoreAccount = @"Agent Hub Secure Store v2";
static NSSet<NSString *> *AllowedServices(void) {
    static NSSet<NSString *> *services;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        services = [NSSet setWithArray:@[
            @"local.agenthub.admin-token",
            @"local.agenthub.device-secret",
            @"local.agenthub.backup-secret",
            @"local.agenthub.qa.admin-token",
            @"local.agenthub.qa.device-secret",
            @"local.agenthub.qa.backup-secret"
        ]];
    });
    return services;
}

static BOOL ParentIsAgentHub(void) {
    pid_t parentPID = getppid();
    char executablePath[PROC_PIDPATHINFO_MAXSIZE] = {0};
    if (parentPID <= 1 ||
        proc_pidpath(parentPID, executablePath, sizeof(executablePath)) <= 0) {
        return NO;
    }

    NSString *path = [NSString stringWithUTF8String:executablePath];
    NSArray<NSString *> *executableSuffixes = @[
        @"/Contents/MacOS/AgentHubNative",
        @"/Contents/MacOS/tliao-desktop"
    ];
    NSString *executableSuffix = nil;
    for (NSString *candidate in executableSuffixes) {
        if ([path hasSuffix:candidate]) {
            executableSuffix = candidate;
            break;
        }
    }
    if (!executableSuffix) return NO;
    NSString *bundlePath = [path substringToIndex:path.length - executableSuffix.length];
    NSSet<NSString *> *allowedBundleNames = [NSSet setWithArray:@[
        @"Agent Hub.app",
        @"t聊.app",
        @"t聊 QA.app"
    ]];
    if (![allowedBundleNames containsObject:bundlePath.lastPathComponent]) return NO;

    SecStaticCodeRef parentCode = NULL;
    OSStatus status = SecStaticCodeCreateWithPath(
        (__bridge CFURLRef)[NSURL fileURLWithPath:bundlePath],
        kSecCSDefaultFlags,
        &parentCode
    );
    if (status != errSecSuccess || !parentCode) {
        if (parentCode) CFRelease(parentCode);
        return NO;
    }

    // Accept only the two signed application identities shipped by t聊.
    // The helper still validates the entire bundle and refuses direct Terminal
    // invocation, copied executables and arbitrary parent applications.
    NSArray<NSString *> *identifiers = @[
        @"local.agenthub.native",
        @"com.tliao.desktop",
        @"com.tliao.desktop.qa"
    ];
    BOOL valid = NO;
    for (NSString *identifier in identifiers) {
        SecRequirementRef requirement = NULL;
        NSString *text = [NSString stringWithFormat:@"identifier \"%@\"", identifier];
        status = SecRequirementCreateWithString(
            (__bridge CFStringRef)text,
            kSecCSDefaultFlags,
            &requirement
        );
        if (status == errSecSuccess && requirement) {
            status = SecStaticCodeCheckValidity(
                parentCode,
                kSecCSStrictValidate,
                requirement
            );
            valid = status == errSecSuccess;
        }
        if (requirement) CFRelease(requirement);
        if (valid) break;
    }
    if (parentCode) CFRelease(parentCode);
    return valid;
}

static NSMutableDictionary *BaseQuery(NSString *service) {
    return [@{
        (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
        (__bridge id)kSecAttrService: service,
        (__bridge id)kSecAttrAccount: SecretStoreAccount,
        (__bridge id)kSecUseAuthenticationUI:
            (__bridge id)kSecUseAuthenticationUIFail
    } mutableCopy];
}

static int ReadSecret(NSString *service) {
    NSMutableDictionary *query = BaseQuery(service);
    query[(__bridge id)kSecReturnData] = @YES;
    query[(__bridge id)kSecMatchLimit] = (__bridge id)kSecMatchLimitOne;
    query[(__bridge id)kSecUseAuthenticationUI] =
        (__bridge id)kSecUseAuthenticationUISkip;

    CFTypeRef result = NULL;
    OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &result);
    if (status == errSecItemNotFound) return 2;
    if (status != errSecSuccess || !result) return 3;

    NSData *data = CFBridgingRelease(result);
    if (data.length == 0 || data.length > 4096) return 4;
    ssize_t written = write(STDOUT_FILENO, data.bytes, data.length);
    return written == (ssize_t)data.length ? 0 : 5;
}

static int WriteSecret(NSString *service) {
    NSData *data = NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
    if (data.length == 0 || data.length > 4096) return 4;
    if ([data rangeOfData:[NSData dataWithBytes:"\0" length:1]
                  options:0
                    range:NSMakeRange(0, data.length)].location != NSNotFound) {
        return 4;
    }

    NSMutableDictionary *query = BaseQuery(service);
    NSDictionary *update = @{(__bridge id)kSecValueData: data};
    OSStatus status = SecItemUpdate(
        (__bridge CFDictionaryRef)query,
        (__bridge CFDictionaryRef)update
    );
    if (status == errSecItemNotFound) {
        query[(__bridge id)kSecValueData] = data;
        status = SecItemAdd((__bridge CFDictionaryRef)query, NULL);
    }
    return status == errSecSuccess ? 0 : 3;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (!ParentIsAgentHub()) return 10;
        if (argc != 3) return 11;

        NSString *command = [NSString stringWithUTF8String:argv[1]];
        NSString *service = [NSString stringWithUTF8String:argv[2]];
        if (!command || !service || ![AllowedServices() containsObject:service]) return 12;

        if ([command isEqualToString:@"read"]) return ReadSecret(service);
        if ([command isEqualToString:@"write"]) return WriteSecret(service);
        return 13;
    }
}

#pragma clang diagnostic pop
