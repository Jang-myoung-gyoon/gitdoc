import AppKit
#if canImport(Sparkle)
import Sparkle

// Sparkle's installer retains its standard downgrade and signature checks.
private final class ReinstallComparison: NSObject, SUVersionComparison {
    let installed: String

    init(_ installed: String) { self.installed = installed }

    func compareVersion(_ first: String, toVersion second: String) -> ComparisonResult {
        if first == installed && second == installed { return .orderedAscending }
        return SUStandardVersionComparator.default.compareVersion(first, toVersion: second)
    }
}

private final class GitDocUpdateDriver: SPUStandardUserDriver {
    var allowsUpdate: ((SUAppcastItem, SPUUserUpdateState) -> Bool)?

    override func showUpdateFound(with appcastItem: SUAppcastItem, state: SPUUserUpdateState,
                                  reply: @escaping (SPUUserUpdateChoice) -> Void) {
        guard allowsUpdate?(appcastItem, state) == true else {
            reply(.skip)
            return
        }
        super.showUpdateFound(with: appcastItem, state: state) { [weak self] choice in
            if choice == .install && self?.allowsUpdate?(appcastItem, state) != true {
                reply(.skip)
            } else {
                reply(choice)
            }
        }
    }
}

private struct UpdateOffer {
    let item: SUAppcastItem
    let token = UUID().uuidString
    let deadline = ProcessInfo.processInfo.systemUptime + 300

    func matches(_ candidate: SUAppcastItem) -> Bool {
        ProcessInfo.processInfo.systemUptime < deadline
            && item.fileURL == candidate.fileURL
            && NSDictionary(dictionary: item.propertiesDictionary).isEqual(to: candidate.propertiesDictionary)
    }
}
#endif

@main
final class Launcher: NSObject, NSApplicationDelegate {
    private var link: String?
    private var runner: Process?
    private var otherWindows: [Process] = []
    private var queuedLink: String?
    private var started = false
    private var relaunching = false
    #if canImport(Sparkle)
    private var updates: SPUUpdater?
    private var offer: UpdateOffer?
    private var approved: UpdateOffer?
    private var latestItem: SUAppcastItem?
    private var rejected = false
    private var pendingCommand = Data()
    #endif
    private var toDesktop: FileHandle?
    private var fromDesktop: FileHandle?
    private enum UpdateCheck { case info, install }
    private var check: UpdateCheck?

    static func main() {
        let application = NSApplication.shared
        let delegate = Launcher()
        application.delegate = delegate
        application.setActivationPolicy(.accessory)
        withExtendedLifetime(delegate) { application.run() }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard let url = urls.last, url.scheme == "gitdoc", url.host == "open" else { return }
        if started {
            if check == .install { queuedLink = url.absoluteString }
            else { launchDesktop(url.absoluteString, primary: false) }
        } else {
            link = url.absoluteString
            launch()
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        DispatchQueue.main.async { self.launch() }
    }

    private func launch() {
        guard !started else { return }
        started = true
        let initial = CommandLine.arguments.dropFirst().first
        launchDesktop(link ?? initial ?? "gitdoc://open/", primary: true)
    }

    private func launchDesktop(_ destination: String, primary: Bool) {
        let packaged = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/app")
        let root = FileManager.default.fileExists(atPath: packaged.appendingPathComponent("desktop/bridge.py").path)
            ? packaged : Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
        let process = Process()
        process.executableURL = Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/gitdoc-desktop")
        process.arguments = [destination]
        process.currentDirectoryURL = root
        var environment = ProcessInfo.processInfo.environment
        if environment["DOCVERS_ROOT"] == nil { environment["DOCVERS_ROOT"] = root.path }
        environment.removeValue(forKey: "DOCVERS_SPARKLE_PIPE")
        if primary && enableUpdates(for: process) { environment["DOCVERS_SPARKLE_PIPE"] = "1" }
        process.environment = environment
        process.terminationHandler = { [weak self] process in
            DispatchQueue.main.async {
                guard let self else { return }
                if primary {
                    self.fromDesktop?.readabilityHandler = nil
                    self.toDesktop = nil
                    self.runner = nil
                } else {
                    self.otherWindows.removeAll { $0 === process }
                }
                if self.runner == nil && self.otherWindows.isEmpty && !self.relaunching {
                    NSApp.terminate(nil)
                }
            }
        }
        do {
            try process.run()
            if primary { runner = process }
            else { otherWindows.append(process) }
        } catch {
            let alert = NSAlert()
            alert.messageText = "GitDoc을 시작할 수 없습니다."
            alert.informativeText = error.localizedDescription
            alert.runModal()
            if primary { NSApp.terminate(nil) }
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if relaunching || (runner == nil && otherWindows.isEmpty) { return .terminateNow }
        return .terminateCancel
    }
}

#if canImport(Sparkle)
extension Launcher: SPUUpdaterDelegate {
    private func enableUpdates(for process: Process) -> Bool {
        let host = Bundle.main
        guard let feed = host.object(forInfoDictionaryKey: "SUFeedURL") as? String,
              feed == "https://github.com/Jang-myoung-gyoon/gitdoc/releases/latest/download/gitdoc-macos-arm64-appcast.xml",
              let key = host.object(forInfoDictionaryKey: "SUPublicEDKey") as? String,
              Data(base64Encoded: key)?.count == 32,
              !host.bundleURL.path.contains("/AppTranslocation/"),
              (try? host.bundleURL.resourceValues(forKeys: [.volumeIsReadOnlyKey]).volumeIsReadOnly) == false
        else { return false }

        let request = Pipe()
        let response = Pipe()
        process.standardOutput = request
        process.standardInput = response
        toDesktop = response.fileHandleForWriting
        fromDesktop = request.fileHandleForReading
        fromDesktop?.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            guard !bytes.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async { self?.handle(bytes) }
        }
        return true
    }

    private func handle(_ bytes: Data) {
        pendingCommand.append(bytes)
        while let newline = pendingCommand.firstIndex(of: 10) {
            let command = String(data: pendingCommand.prefix(upTo: newline), encoding: .utf8)
            pendingCommand.removeSubrange(...newline)
            if command == "info" {
                startCheck()
            } else if let fields = command?.split(separator: " "), fields.count == 3, fields[0] == "install" {
                startCheck(version: String(fields[1]), token: String(fields[2]))
            }
        }
        if pendingCommand.count > 128 { pendingCommand.removeAll() }
    }

    private func reply(_ result: String) {
        guard runner?.isRunning == true else { return }
        try? toDesktop?.write(contentsOf: Data((result + "\n").utf8))
    }

    private var installed: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? ""
    }

    private func startCheck(version: String? = nil, token: String? = nil) {
        guard check == nil else { return }
        let previousOffer = offer
        offer = nil
        if let version {
            guard let offer = previousOffer, offer.token == token, offer.item.versionString == version,
                  ProcessInfo.processInfo.systemUptime < offer.deadline else {
                reply("error")
                return
            }
            guard !otherWindows.contains(where: { $0.isRunning }) else {
                reply("other-windows")
                return
            }
            approved = offer
        }
        if updates == nil {
            let host = Bundle.main
            let driver = GitDocUpdateDriver(hostBundle: host, delegate: nil)
            driver.allowsUpdate = { [weak self] item, state in
                guard let self else { return false }
                let allowed = state.stage == .notDownloaded && self.permitsInstallation(item)
                if !allowed { self.rejected = true }
                return allowed
            }
            let updater = SPUUpdater(hostBundle: host, applicationBundle: host, userDriver: driver, delegate: self)
            do {
                try updater.start()
            } catch {
                approved = nil
                reply("error")
                return
            }
            updater.automaticallyChecksForUpdates = false
            updates = updater
        }
        guard let updater = updates, updater.canCheckForUpdates, !updater.sessionInProgress else {
            approved = nil
            reply("error")
            return
        }
        latestItem = nil
        rejected = false
        if version == nil {
            check = .info
            updater.checkForUpdateInformation()
        } else {
            check = .install
            NSApp.activate(ignoringOtherApps: true)
            updater.checkForUpdates()
        }
    }

    private func official(_ item: SUAppcastItem) -> Bool {
        let version = item.versionString
        return item.signingValidationStatus == .succeeded
            && item.displayVersionString == version
            && item.fileURL?.absoluteString == "https://github.com/Jang-myoung-gyoon/gitdoc/releases/download/v\(version)/GitDoc-\(version)-macos-arm64.dmg"
            && item.installationType == "application"
            && !item.isDeltaUpdate && !item.isInformationOnlyUpdate
            && item.minimumOperatingSystemVersionIsOK && item.maximumOperatingSystemVersionIsOK
            && item.minimumUpdateVersionIsOK && item.arm64HardwareRequirementIsOK
    }

    func updater(_ updater: SPUUpdater, didFinishLoading appcast: SUAppcast) {
        guard appcast.signingValidationStatus == .succeeded else { return }
        let stableItems = appcast.items.filter {
            $0.isMacOsUpdate && ($0.channel ?? "").isEmpty && $0.versionString.range(
                of: #"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$"#,
                options: .regularExpression
            ) != nil
        }
        let comparator = SUStandardVersionComparator.default
        if let latest = stableItems.max(by: {
            comparator.compareVersion($0.versionString, toVersion: $1.versionString) == .orderedAscending
        }), stableItems.filter({ $0.versionString == latest.versionString }).count == 1 {
            latestItem = latest
        }
    }

    func versionComparator(for updater: SPUUpdater) -> (any SUVersionComparison)? {
        guard approved?.item.versionString == installed else { return nil }
        return ReinstallComparison(installed)
    }

    private func permitsInstallation(_ item: SUAppcastItem) -> Bool {
        guard check == .install, let approved, let latestItem, official(item),
              !otherWindows.contains(where: { $0.isRunning }),
              approved.matches(latestItem), approved.matches(item) else { return false }
        return SUStandardVersionComparator.default.compareVersion(installed, toVersion: item.versionString)
            != .orderedDescending
    }

    func updater(_ updater: SPUUpdater, shouldProceedWithUpdate item: SUAppcastItem, updateCheck: SPUUpdateCheck) throws {
        if check == .info || permitsInstallation(item) { return }
        throw NSError(domain: "GitDocUpdate", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "릴리스가 변경되었습니다. 업데이트를 다시 확인하세요."
        ])
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        guard let completed = check else { return }
        check = nil
        approved = nil
        let failure = error as NSError?
        let sparkleError = failure?.domain == SUSparkleErrorDomain ? failure?.code : nil
        let noUpdate = sparkleError == Int(SUError.noUpdateError.rawValue)
        let canceled = sparkleError == Int(SUError.installationCanceledError.rawValue)
        if completed == .install {
            reply(!rejected && (canceled || failure == nil) ? "dismissed" : "error")
        } else if (failure == nil || noUpdate), let item = latestItem, official(item) {
            let comparison = SUStandardVersionComparator.default.compareVersion(installed, toVersion: item.versionString)
            if comparison == .orderedDescending {
                reply("older " + item.versionString)
            } else {
                let verified = UpdateOffer(item: item)
                offer = verified
                reply("available " + item.versionString + " " + verified.token)
            }
        } else {
            reply("error")
        }
        if let destination = queuedLink, !relaunching {
            queuedLink = nil
            launchDesktop(destination, primary: false)
        }
    }

    func updaterWillRelaunchApplication(_ updater: SPUUpdater) {
        // The desktop freezes editing during this user-initiated session.
        relaunching = true
        if let process = runner, process.isRunning {
            process.terminate()
            process.waitUntilExit()
        }
    }

}
#else
extension Launcher {
    private func enableUpdates(for process: Process) -> Bool { false }
}
#endif
