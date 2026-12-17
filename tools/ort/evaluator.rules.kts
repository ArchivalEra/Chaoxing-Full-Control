/*
 * Static-Contract ORT Evaluator Rules (Contract v2 / License l2)
 *
 * Uses ORT's native policy model (no external waivers.json):
 *   1. Evaluates ScanCode-backed `license-classifications.yml` (2,000+ licenses).
 *   2. Evaluates OSADL `CompatibilityMatrix` + ORT classifications for entries outside OSADL's
 *      120-row subset (`Compatibility.UNKNOWN`).
 *   3. Defers reviewed curations, exclusions, and rule resolutions to ORT's native
 *      `.ort.yml` / `resolutions.yml` mechanisms.
 */

import org.ossreviewtoolkit.evaluator.osadl.Compatibility
import org.ossreviewtoolkit.evaluator.osadl.CompatibilityMatrix

fun getCategoryLicenses(name: String): Set<SpdxSingleLicenseExpression> =
    licenseClassifications.licensesByCategory[name].orEmpty()

val permissiveLicenses = getCategoryLicenses("permissive")
val publicDomainLicenses = getCategoryLicenses("public-domain")
val copyleftLicenses = getCategoryLicenses("copyleft")
val copyleftLimitedLicenses = getCategoryLicenses("copyleft-limited")

val forbiddenCategories = listOf(
    "commercial",
    "non-commercial",
    "free-restricted",
    "proprietary-free",
    "source-available",
    "generic",
    "unknown",
    "unstated-license",
)

val allowedHandledLicenses = (
    permissiveLicenses + publicDomainLicenses + copyleftLicenses + copyleftLimitedLicenses
).toSet()

val ruleSet = ruleSet(ortResult, licenseInfoResolver) {
    val licenseView = LicenseView.CONCLUDED_OR_DECLARED_AND_DETECTED

    packageRule("NO_LICENSE_IN_PACKAGE") {
        require {
            -isExcluded()
        }
        val resolved = resolvedLicenseInfo.filterExcluded().licenses
        if (resolved.isEmpty()) {
            error(
                message = "Package '${pkg.metadata.id.toCoordinates()}' has no concluded, declared, or detected license.",
                howToFix = "Declare a valid SPDX license or curate via ORT package curations."
            )
        }
    }

    packageRule("FORBIDDEN_OR_UNHANDLED_LICENSE") {
        require {
            -isExcluded()
        }
        licenseRule("FORBIDDEN_OR_UNHANDLED_LICENSE", licenseView) {
            require {
                -isExcluded()
            }
            val forbiddenMatches = forbiddenCategories.filter { cat -> license in getCategoryLicenses(cat) }
            if (forbiddenMatches.isNotEmpty()) {
                error(
                    message = "Package '${pkg.metadata.id.toCoordinates()}' carries forbidden license '$license' " +
                        "(categories: ${forbiddenMatches.joinToString(", ")}).",
                    howToFix = "Replace the dependency, curate via ORT, or record a legal resolution in ORT resolutions.yml."
                )
            } else if (license !in allowedHandledLicenses) {
                error(
                    message = "Package '${pkg.metadata.id.toCoordinates()}' carries unhandled/unclassified license '$license'.",
                    howToFix = "Map to a categorized SPDX ID or resolve in ORT resolutions.yml."
                )
            }
        }
    }

    dependencyRule("OSADL_AND_ORT_COMPATIBILITY") {
        require {
            -isExcluded()
        }
        val projectInfo = licenseInfoResolver.resolveLicenseInfo(project.id).filterExcluded()
            .applyChoices(ortResult.getRepositoryLicenseChoices(), licenseView)
        val outboundLicenses = projectInfo.licenses.map { it.license }

        licenseRule("OSADL_AND_ORT_COMPATIBILITY", licenseView) {
            require {
                -isExcluded()
            }
            outboundLicenses.forEach { outbound ->
                val info = CompatibilityMatrix.getCompatibilityInfo(outbound.simpleLicense(), license.simpleLicense())
                if (info.compatibility in Compatibility.COMPATIBLE_VALUES) return@forEach

                val projectCoords = project.id.toCoordinates()
                val depCoords = dependency.id.toCoordinates()
                when (info.compatibility) {
                    Compatibility.UNKNOWN -> {
                        val safePublicDomain = license in publicDomainLicenses
                        val safePermissive = license in permissiveLicenses && outbound !in publicDomainLicenses
                        if (!safePublicDomain && !safePermissive) {
                            error(
                                message = "Outbound '$outbound' ('$projectCoords') and inbound '$license' ('$depCoords') " +
                                    "are outside OSADL green cells and not permissive/public-domain in ORT classifications.",
                                howToFix = "Review compatibility and resolve via ORT resolutions.yml if legally permissible."
                            )
                        }
                    }

                    Compatibility.CONTEXTUAL -> error(
                        message = "Outbound '$outbound' ('$projectCoords') and inbound '$license' ('$depCoords') " +
                            "depend on integration context (${info.explanation}).",
                        howToFix = "Verify linking/integration conditions and document in ORT resolutions.yml."
                    )

                    else -> error(
                        message = "Outbound '$outbound' ('$projectCoords') is incompatible with inbound " +
                            "'$license' ('$depCoords') under OSADL (${info.compatibility}): ${info.explanation}",
                        howToFix = "Remove dependency '$depCoords', re-license '$projectCoords', or resolve in ORT resolutions.yml."
                    )
                }
            }
        }
    }
}

ruleViolations += ruleSet.violations
