// Mac clipboard watcher, run with: osascript -l JavaScript clipwatch.js
//
// Writes a line to stdout each time the Mac clipboard changes:
//     CLIP <change count> <the text in base64, or "-" when it isn't text>
// and "PING" every 5 seconds, so a dead SSH connection is noticed (the write
// fails and the script ends; rdp-mac-clipboard.sh then reconnects).
//
// macOS counts every clipboard change (NSPasteboard changeCount), so checking
// that number 10 times a second is cheap and local: it never touches the
// network, and the text is read only when it changed.
ObjC.import('AppKit');

const pb = $.NSPasteboard.generalPasteboard;
const out = $.NSFileHandle.fileHandleWithStandardOutput;

function send(line) {
    out.writeData($(line + "\n").dataUsingEncoding($.NSUTF8StringEncoding));
}

function run() {
    let last = -1;
    let idle = 0;
    while (true) {
        const count = pb.changeCount;
        if (count !== last) {
            last = count;
            const text = ObjC.unwrap(pb.stringForType($.NSPasteboardTypeString));
            if (typeof text === 'string') {
                const data = $(text).dataUsingEncoding($.NSUTF8StringEncoding);
                send("CLIP " + count + " " +
                     ObjC.unwrap(data.base64EncodedStringWithOptions(0)));
            } else {
                send("CLIP " + count + " -");
            }
            idle = 0;
        } else if (++idle >= 50) {
            send("PING");
            idle = 0;
        }
        $.NSThread.sleepForTimeInterval(0.1);
    }
}
