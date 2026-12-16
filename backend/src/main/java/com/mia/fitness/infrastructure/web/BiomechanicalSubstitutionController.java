package com.mia.fitness.infrastructure.web;

import com.mia.fitness.application.dto.BiomechanicalAlternativeDto;
import com.mia.fitness.application.dto.BiomechanicsAgentRequestDto;
import com.mia.fitness.application.dto.BiomechanicsAgentResponseDto;
import com.mia.fitness.application.dto.BiomechanicsFeedbackRequestDto;
import com.mia.fitness.application.dto.SubstitutionRequestDto;
import com.mia.fitness.application.dto.TelemetryAnalysisResponseDto;
import com.mia.fitness.application.dto.VideoTelemetryDto;
import com.mia.fitness.application.service.BiomechanicalSubstitutionService;
import com.mia.fitness.application.service.VideoTelemetryAnalysisService;
import com.mia.fitness.infrastructure.client.BiomechanicsAgentClient;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.security.SecurityRequirement;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.*;

import java.util.List;

@RestController
@RequestMapping("/api/v1/biomechanics")
@Tag(name = "Biomechanical Substitution & Vision Telemetry", description = "Sustitución cinemática y análisis de telemetría de vídeo")
@SecurityRequirement(name = "bearerAuth")
public class BiomechanicalSubstitutionController {

    private final BiomechanicalSubstitutionService substitutionService;
    private final VideoTelemetryAnalysisService videoTelemetryService;
    private final BiomechanicsAgentClient biomechanicsAgentClient;

    public BiomechanicalSubstitutionController(
            BiomechanicalSubstitutionService substitutionService,
            VideoTelemetryAnalysisService videoTelemetryService,
            BiomechanicsAgentClient biomechanicsAgentClient
    ) {
        this.substitutionService = substitutionService;
        this.videoTelemetryService = videoTelemetryService;
        this.biomechanicsAgentClient = biomechanicsAgentClient;
    }

    @PostMapping("/substitute")
    @Operation(summary = "Sustitución cinemática por molestia articular",
            description = "Embebe la consulta y recupera por distancia coseno (<=>) las alternativas más cercanas, " +
                    "devolviendo la similitud real calculada por PostgreSQL")
    public ResponseEntity<List<BiomechanicalAlternativeDto>> getSubstitutes(
            @Valid @RequestBody SubstitutionRequestDto request
    ) {
        List<BiomechanicalAlternativeDto> substitutes = substitutionService.findJointFriendlySubstitutes(request);
        return ResponseEntity.ok(substitutes);
    }

    @PostMapping("/video-telemetry")
    @Operation(summary = "Procesar telemetría biomecánica de vídeo (Edge Computing)",
            description = "Recibe los ángulos y alertas calculados en el dispositivo móvil fotograma a fotograma y devuelve diagnóstico y recomendaciones")
    public ResponseEntity<TelemetryAnalysisResponseDto> analyzeVideoTelemetry(
            @AuthenticationPrincipal String username,
            @Valid @RequestBody VideoTelemetryDto telemetry
    ) {
        TelemetryAnalysisResponseDto analysis = videoTelemetryService.processTelemetry(username, telemetry);
        return ResponseEntity.ok(analysis);
    }

    @PostMapping("/analyze-keyframes")
    @Operation(summary = "Análisis biomecánico determinista + RAG vía Agente Python",
            description = "Reenvía los landmarks clave de MediaPipe al microservicio FastAPI para cálculo " +
                    "geométrico exacto, guardrails y diagnóstico técnico con pgvector")
    public ResponseEntity<BiomechanicsAgentResponseDto> analyzeKeyframesWithAgent(
            @Valid @RequestBody BiomechanicsAgentRequestDto request
    ) {
        BiomechanicsAgentResponseDto analysis = biomechanicsAgentClient.analyzeKeyframes(request);
        return ResponseEntity.ok(analysis);
    }

    @PostMapping("/feedback")
    @Operation(summary = "Guardar ajuste técnico en memoria RAG del Agente Python",
            description = "Almacena correcciones del entrenador en pgvector para mejorar futuros análisis")
    public ResponseEntity<java.util.Map<String, Object>> saveAgentFeedback(
            @Valid @RequestBody BiomechanicsFeedbackRequestDto feedback
    ) {
        return ResponseEntity.ok(biomechanicsAgentClient.saveFeedback(feedback));
    }
}
