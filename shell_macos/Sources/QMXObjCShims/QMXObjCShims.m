#import "QMXObjCShims.h"

NSString * _Nullable QMXPerformCatchingException(void (^block)(void)) {
    @try {
        block();
        return nil;
    } @catch (NSException *exception) {
        NSString *name = exception.name ?: @"NSException";
        NSString *reason = exception.reason ?: @"unknown";
        return [NSString stringWithFormat:@"%@: %@", name, reason];
    }
}
