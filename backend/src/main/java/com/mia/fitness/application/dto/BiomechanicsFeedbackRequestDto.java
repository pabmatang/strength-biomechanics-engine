package com.mia.fitness.application.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;

public record BiomechanicsFeedbackRequestDto(
        @JsonProperty("exercise_id")
        @NotBlank(message = "exercise_id is required")
        String exerciseId,

        @JsonProperty("machine_brand_model")
        String machineBrandModel,

        @JsonProperty("correction_note")
        @NotBlank(message = "correction_note is required")
        @Size(min = 5, message = "correction_note must be at least 5 characters")
        String correctionNote,

        @JsonProperty("camera_view")
        String cameraView
) {}
