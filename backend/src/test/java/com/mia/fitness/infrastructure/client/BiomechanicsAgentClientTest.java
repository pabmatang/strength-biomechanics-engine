package com.mia.fitness.infrastructure.client;

import com.mia.fitness.application.dto.BiomechanicsAgentRequestDto;
import com.mia.fitness.application.dto.BiomechanicsAgentResponseDto;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;

import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withServerError;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

class BiomechanicsAgentClientTest {

    private BiomechanicsAgentRequestDto sampleRequest(String cameraView) {
        var stretch = new BiomechanicsAgentRequestDto.KeyframeLandmarks(
                Map.of(
                        "shoulder", new BiomechanicsAgentRequestDto.LandmarkPoint(0.45, 0.35, 0.95),
                        "hip", new BiomechanicsAgentRequestDto.LandmarkPoint(0.60, 0.50, 0.95),
                        "knee", new BiomechanicsAgentRequestDto.LandmarkPoint(0.55, 0.72, 0.95),
                        "ankle", new BiomechanicsAgentRequestDto.LandmarkPoint(0.55, 0.92, 0.95)
                ),
                null
        );
        return new BiomechanicsAgentRequestDto(
                "romanian_deadlift",
                "Barra Olímpica",
                cameraView,
                new BiomechanicsAgentRequestDto.KeyframesPayload(stretch, stretch),
                new BiomechanicsAgentRequestDto.TrainingContext(8, 1.5, 2)
        );
    }

    @Test
    void mapsAnalyzedResponseFromPythonAgent() {
        RestClient.Builder builder = RestClient.builder().baseUrl("http://localhost:8000");
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        BiomechanicsAgentClient client = new BiomechanicsAgentClient(builder.build());

        String json = """
                {
                  "status": "analyzed",
                  "computed_metrics": {
                    "stretch_primary_angle_deg": 68.4,
                    "contraction_primary_angle_deg": 176.2,
                    "rom_degrees": 107.8,
                    "stretch_secondary_angle_deg": 161.0,
                    "contraction_secondary_angle_deg": 174.0,
                    "stretch_moment_arm_norm": 0.74,
                    "contraction_moment_arm_norm": 0.12,
                    "primary_joint_name": "hip"
                  },
                  "resistance_profile_match": "Perfil gravitatorio máximo en estiramiento.",
                  "primary_correction": "Mantén la barra rozando los muslos durante la bajada.",
                  "hypertrophy_notes": "Alto estímulo en isquiosurales.",
                  "confidence_warnings": []
                }
                """;

        server.expect(requestTo("http://localhost:8000/api/v1/analyze"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withSuccess(json, MediaType.APPLICATION_JSON));

        BiomechanicsAgentResponseDto res = client.analyzeKeyframes(sampleRequest("lateral"));
        assertEquals("analyzed", res.status());
        assertEquals(107.8, res.computedMetrics().romDegrees());
        assertEquals("hip", res.computedMetrics().primaryJointName());
        assertTrue(res.confidenceWarnings().isEmpty());
        server.verify();
    }

    @Test
    void mapsLowConfidenceAndGracefulFallbackOnServerError() {
        RestClient.Builder builder = RestClient.builder().baseUrl("http://localhost:8000");
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        BiomechanicsAgentClient client = new BiomechanicsAgentClient(builder.build());

        server.expect(requestTo("http://localhost:8000/api/v1/analyze"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withServerError());

        BiomechanicsAgentResponseDto res = client.analyzeKeyframes(sampleRequest("frontal"));
        assertEquals("low_confidence", res.status());
        assertFalse(res.confidenceWarnings().isEmpty());
        assertTrue(res.confidenceWarnings().get(0).contains("unavailable"));
        server.verify();
    }
}
