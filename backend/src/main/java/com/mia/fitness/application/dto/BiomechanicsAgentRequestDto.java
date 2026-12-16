package com.mia.fitness.application.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;

import java.util.Map;

public record BiomechanicsAgentRequestDto(
        @JsonProperty("exercise_id")
        @NotBlank(message = "exercise_id is required")
        String exerciseId,

        @JsonProperty("machine_brand_model")
        String machineBrandModel,

        @JsonProperty("camera_view")
        @NotBlank(message = "camera_view is required")
        String cameraView,

        @NotNull
        @Valid
        KeyframesPayload keyframes,

        @JsonProperty("training_context")
        @NotNull
        @Valid
        TrainingContext trainingContext
) {
    public record LandmarkPoint(
            double x,
            double y,
            double visibility
    ) {}

    public record LoadVector(
            @NotNull LandmarkPoint origin,
            @JsonProperty("direction_point") @NotNull LandmarkPoint directionPoint
    ) {}

    public record KeyframeLandmarks(
            @NotNull Map<String, LandmarkPoint> landmarks,
            @JsonProperty("load_vector") LoadVector loadVector
    ) {}

    public record KeyframesPayload(
            @JsonProperty("peak_stretch") @NotNull @Valid KeyframeLandmarks peakStretch,
            @JsonProperty("peak_contraction") @NotNull @Valid KeyframeLandmarks peakContraction
    ) {}

    public record TrainingContext(
            @JsonProperty("reps_completed") @Min(0) int repsCompleted,
            @JsonProperty("target_rir") Double targetRir,
            @JsonProperty("set_number") @Min(1) int setNumber
    ) {}
}
