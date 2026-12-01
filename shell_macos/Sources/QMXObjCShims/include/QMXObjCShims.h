#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// Executes \c block immediately and returns nil when no Objective-C exception
/// escaped; otherwise returns "NAME: reason".
///
/// AVFoundation raises NSException (not NSError) for invalid audio formats.
/// Such exceptions must never unwind through Swift async frames: the Swift 6
/// concurrency runtime can leave its current-executor TLS dangling and later
/// crash an unrelated @MainActor boundary (swiftlang/swift#94156, #89197).
FOUNDATION_EXPORT NSString * _Nullable QMXPerformCatchingException(void (^block)(void));

NS_ASSUME_NONNULL_END
