// SPDX-License-Identifier: GPL-3.0-or-later
#import <AppKit/AppKit.h>

// Return B for a browser, N for other apps and ? when unavailable. Do not send app identifiers,
// window titles or browsing information across the input socket.
char mac_browser_state(void) {
  @autoreleasepool {
    NSString *bundle = NSWorkspace.sharedWorkspace.frontmostApplication.bundleIdentifier;
    if (!bundle.length) return '?';
    NSArray *browsers = @[
      @"com.apple.Safari", @"com.apple.SafariTechnologyPreview",
      @"com.google.Chrome", @"com.google.Chrome.beta", @"com.google.Chrome.canary",
      @"org.chromium.Chromium", @"com.microsoft.edgemac", @"org.mozilla.firefox",
      @"org.mozilla.firefoxdeveloperedition", @"org.mozilla.nightly", @"com.brave.Browser",
      @"com.operasoftware.Opera", @"com.vivaldi.Vivaldi", @"company.thebrowser.Browser"
    ];
    return [browsers containsObject:bundle] ? 'B' : 'N';
  }
}
