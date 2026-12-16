package com.mia.fitness.application.dto;

import com.fasterxml.jackson.annotation.JsonProperty;

import java.util.List;

public record BiomechanicsAgentResponseDto(
        String status,
        @JsonProperty("computed_metrics") ComputedMetrics computedMetrics,
        @JsonProperty("resistance_profile_match") String resistanceProfileMatch,
        @JsonProperty("primary_correction") String primaryCorrection,
        @JsonProperty("hypertrophy_notes") String hypertrophyNotes,
        @JsonProperty("confidence_warnings") List<String> confidenceWarnings
) {
    public record ComputedMetrics(
            @JsonProperty("stretch_primary_angle_deg") Double stretchPrimaryAngleDeg,
            @JsonProperty("contraction_primary_angle_deg") Double contractionPrimaryAngleDeg,
            @JsonProperty("rom_degrees") Double romDegrees,
            @JsonProperty("stretch_secondary_angle_deg") Double stretchSecondaryAngleDeg,
            @JsonProperty("contraction_secondary_angle_deg") Double contractionSecondaryAngleDeg,
            @JsonProperty("stretch_moment_arm_norm") Double stretchMomentArmNorm,
            @JsonProperty("contraction_moment_arm_norm") Double contractionMomentArmNorm,
            @JsonProperty("primary_joint_name") String primaryJointName
    ) {}
}
